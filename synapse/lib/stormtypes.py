import os
import bz2
import copy
import gzip
import math
import time
import regex
import types
import base64
import pprint
import struct
import asyncio
import decimal
import hashlib
import inspect
import logging
import binascii
import datetime
import calendar
import functools
import contextlib
import collections

import synapse.exc as s_exc
import synapse.common as s_common
import synapse.telepath as s_telepath

import synapse.lib.coro as s_coro
import synapse.lib.json as s_json
import synapse.lib.node as s_node
import synapse.lib.time as s_time
import synapse.lib.cache as s_cache
import synapse.lib.const as s_const
import synapse.lib.queue as s_queue
import synapse.lib.scope as s_scope
import synapse.lib.agenda as s_agenda
import synapse.lib.msgpack as s_msgpack
import synapse.lib.schemas as s_schemas
import synapse.lib.urlhelp as s_urlhelp
import synapse.lib.stormctrl as s_stormctrl
import synapse.lib.httpclient as s_httpclient

logger = logging.getLogger(__name__)

class Undef:
    _storm_typename = 'undef'

    # a singleton sentinel, so give it a stable repr: the default object repr
    # carries a memory address, which renders into generated command help and
    # makes that documentation differ on every build.
    def __repr__(self):
        return '$lib.undef'

    async def stormrepr(self):
        return repr(self)

undef = Undef()

def confirm(perm, gateiden=None):
    s_scope.get('runt').confirm(perm, gateiden=gateiden)

def allowed(perm, gateiden=None):
    return s_scope.get('runt').allowed(perm, gateiden=gateiden)

def confirmEasyPerm(item, perm, mesg=None):
    return s_scope.get('runt').confirmEasyPerm(item, perm, mesg=mesg)

def allowedEasyPerm(item, perm):
    return s_scope.get('runt').allowedEasyPerm(item, perm)

def strifyHttpArg(item, multi=False):
    if isinstance(item, (list, tuple)):
        return [(str(k), str(v)) for (k, v) in item]
    elif isinstance(item, dict):
        retn = {}
        for name, valu in item.items():
            if isinstance(valu, (list, tuple)) and multi:
                retn[str(name)] = [str(v) for v in valu]
            else:
                retn[str(name)] = str(valu)
        return retn
    return item

async def resolveCoreProxyUrl(valu):
    '''
    Resolve a proxy value to a proxy URL.

    Args:
        valu (str|bool): The proxy value.

    Returns:
        (str|None): A proxy URL string or None.
    '''
    runt = s_scope.get('runt')

    match valu:
        case True:
            return await runt.view.core.getConfOpt('http:proxy')

        case False:
            runt.confirm(('inet', 'http', 'proxy'))
            return None

        case str():
            runt.confirm(('inet', 'http', 'proxy'))
            return valu

        case _:
            raise s_exc.BadArg(mesg='HTTP proxy argument must be a string or bool.')

async def resolveAxonProxyArg(valu):
    '''
    Resolve a proxy value to the kwarg to set for an Axon HTTP call.

    Args:
        valu (str|bool): The proxy value.

    Returns:
        A proxy URL or boolean.
    '''
    if valu is True:
        return True
    elif valu is False or isinstance(valu, str):
        runt = s_scope.get('runt')
        runt.confirm(('inet', 'http', 'proxy'))
        return valu
    else:
        raise s_exc.BadArg(mesg='HTTP proxy argument must be a string or bool.')

class StormTypesRegistry:
    # The following types are currently undefined.
    base_undefined_types = (
        'any',
        'int',
        'lib',  # lib.import
        'null',
        'time',
        'prim',
        'undef',
        'float',
        'generator',
    )
    undefined_types = set(base_undefined_types)
    known_types = set()
    rtypes = collections.defaultdict(set)  # callable -> return types, populated on demand.

    def __init__(self):
        self._LIBREG = {}
        self._TYPREG = {}
        self._libdocs = None
        self._typedocs = None

    def _clearDocsCache(self):
        self._libdocs = None
        self._typedocs = None

    def addStormLib(self, path, ctor):
        if path in self._LIBREG:
            raise Exception('cannot register a library twice')
        assert isinstance(path, tuple)
        self._LIBREG[path] = ctor
        self._clearDocsCache()

    def delStormLib(self, path):
        if not self._LIBREG.pop(path, None):
            raise Exception('no such path!')
        self._clearDocsCache()

    def addStormType(self, path, ctor):
        if path in self._TYPREG:
            raise Exception('cannot register a type twice')
        assert ctor._storm_typename is not None, f'path={path} ctor={ctor}'
        self._TYPREG[path] = ctor
        self.known_types.add(ctor._storm_typename)
        self.undefined_types.discard(ctor._storm_typename)
        self._clearDocsCache()

    def delStormType(self, path):
        ctor = self._TYPREG.pop(path, None)
        if ctor is None:
            raise Exception('no such path!')
        self.known_types.discard(ctor._storm_typename)
        self.undefined_types.add(ctor._storm_typename)
        self._clearDocsCache()

    def registerLib(self, ctor):
        '''Decorator to register a StormLib'''
        path = getattr(ctor, '_storm_lib_path', s_common.novalu)
        if path is s_common.novalu:
            raise Exception('no key!')
        self.addStormLib(path, ctor)

        for info in ctor._storm_locals:
            rtype = info.get('type')
            if isinstance(rtype, dict) and rtype.get('type') == 'function':
                if (fname := rtype.get('_funcname')) == '_storm_query':
                    continue

                if (func := getattr(ctor, fname, None)) is not None:
                    funcpath = '.'.join(('lib',) + ctor._storm_lib_path + (info['name'],))
                    func._storm_funcpath = f"${funcpath}"

        return ctor

    def registerType(self, ctor):
        '''Decorator to register a StormPrim'''
        self.addStormType(ctor.__name__, ctor)

        for info in ctor._storm_locals:
            rtype = info.get('type')
            if isinstance(rtype, dict) and rtype.get('type') == 'function':
                fname = rtype.get('_funcname')
                if (func := getattr(ctor, fname, None)) is not None:
                    func._storm_funcpath = f"{ctor._storm_typename}.{info['name']}"

        return ctor

    def iterLibs(self):
        return list(self._LIBREG.items())

    def iterTypes(self):
        return list(self._TYPREG.items())

    def _validateInfo(self, obj, info, name):
        # Check the rtype of the info to see if its a dict; and  if so,
        # validate it has the _funcname key pointing to the to a
        # callable on the obj, and that the documented arguments match
        # those of the callable. The _funcname key is removed.

        rtype = info.get('type')
        if isinstance(rtype, dict):
            rname = rtype.get('type')
            rname = copy.deepcopy(rname)  # Make a mutable copy we're going to modify

            if isinstance(rname, tuple):
                rname = list(rname)

            isstor = False
            isfunc = False
            isgtor = False
            isctor = False

            if rname == 'ctor' or 'ctor' in rname:
                isctor = True
                if isinstance(rname, str):
                    rname = ''
                if isinstance(rname, list):
                    rname.remove('ctor')
                if isinstance(rname, dict):
                    rname.pop('ctor', None)
            if rname == 'function' or 'function' in rname:
                isfunc = True
                if isinstance(rname, str):
                    rname = ''
                if isinstance(rname, list):
                    rname.remove('function')
                if isinstance(rname, dict):
                    rname.pop('function', None)
            if rname == 'gtor' or 'gtor' in rname:
                isgtor = True
                if isinstance(rname, str):
                    rname = ''
                if isinstance(rname, list):
                    rname.remove('gtor')
                if isinstance(rname, dict):
                    rname.pop('gtor', None)
            if rname == 'stor' or 'stor' in rname:
                if isinstance(rname, str):
                    rname = ''
                if isinstance(rname, list):
                    rname.remove('stor')
                if isinstance(rname, dict):
                    rname.pop('stor', None)
                isstor = True

            invalid = (isgtor and isctor) or (isfunc and (isgtor or isctor))
            if invalid:
                mesg = f'Dictionary represents invalid combination of ctors, gtors, locls, and stors [{name} {obj} {info.get("name")}] [{rtype}].'
                raise AssertionError(mesg)

            if rname:
                mesg = f'Dictionary return types represents a unknown rtype [{name} {obj} {info.get("name")}] [{rtype}] [{rname}].'
                raise AssertionError(mesg)

            if isfunc:
                self._validateFunction(obj, info, name)
            if isstor:
                self._validateStor(obj, info, name)
            if isctor:
                self._validateCtor(obj, info, name)
            if isgtor:
                self._validateGtor(obj, info, name)

    def _validateFunction(self, obj, info, name):
        rtype = info.get('type')
        funcname = rtype.get('_funcname')
        if funcname == '_storm_query':
            # Sentinel used for future validation of pure storm
            # functions defined in _storm_query data.
            return
        locl = getattr(obj, funcname, None)
        assert locl is not None, f'bad _funcname=[{funcname}] for {obj} {info.get("name")}'
        args = rtype.get('args', ())
        for idx, arg in enumerate(args):
            argname = arg.get('name')
            assert argname is not None, f'Argument at index {idx} has no name'
            argtype = arg.get('type')
            assert argtype is not None, f'The type for argument {argname} of function {funcname} is unknown'
            if isinstance(argtype, (list, tuple)):
                for atyp in argtype:
                    if atyp not in self.known_types and atyp not in self.undefined_types:
                        raise s_exc.NoSuchType(mesg=f'The argument type {atyp} for arg {argname} of function {obj.__name__}.{funcname} is unknown.', type=argtype)
            else:
                if argtype not in self.known_types and argtype not in self.undefined_types:
                    raise s_exc.NoSuchType(mesg=f'The argument type {argtype} for arg {argname} of function {obj.__name__}.{funcname} is unknown.', type=argtype)
        callsig = getCallSig(locl)
        # Assert the callsigs match
        callsig_args = [str(v).split('=')[0] for v in callsig.parameters.values()]
        assert [d.get('name') for d in
                args] == callsig_args, f'args / callsig args mismatch for {funcname} {name} {obj} {args} {callsig_args}'
        # ensure default values are provided
        for parameter, argdef in zip(callsig.parameters.values(), args):
            pdef = parameter.default  # defaults to inspect._empty for undefined default values.
            adef = argdef.get('default', inspect._empty)
            # Allow $lib.undef as a defined default to represent the undef constant.
            if pdef is undef:
                assert adef == '$lib.undef', \
                    f'Expected $lib.undef for default value {obj} {funcname}, defvals {pdef} != {adef} for {parameter}'
            else:
                assert pdef == adef, \
                    f'Default value mismatch for {obj} {funcname}, defvals {pdef} != {adef} for {parameter}'

    def _validateStor(self, obj, info, name):
        rtype = info.get('type')
        funcname = rtype.pop('_storfunc')
        locl = getattr(obj, funcname, None)
        assert locl is not None, f'bad _storfunc=[{funcname}] for {obj} {info.get("name")}'
        args = rtype.get('args')
        assert args is None, f'stors have no defined args funcname=[{funcname}] for {obj} {info.get("name")}'
        callsig = getCallSig(locl)
        # Assert the callsig for a stor has one argument
        callsig_args = [str(v).split('=')[0] for v in callsig.parameters.values()]
        assert len(callsig_args) == 1, f'stor funcs must only have one argument for {obj} {info.get("name")}'

    def _validateCtor(self, obj, info, name):
        rtype = info.get('type')
        funcname = rtype.pop('_ctorfunc')
        locl = getattr(obj, funcname, None)
        assert locl is not None, f'bad _ctorfunc=[{funcname}] for {obj} {info.get("name")}'
        args = rtype.get('args')
        assert args is None, f'ctors have no defined args funcname=[{funcname}] for {obj} {info.get("name")}'
        callsig = getCallSig(locl)
        # Assert the callsig for a ctor has one argument
        callsig_args = [str(v).split('=')[0] for v in callsig.parameters.values()]
        assert len(callsig_args) == 1, f'ctor funcs must only have one argument for {obj} {info.get("name")}'

    def _validateGtor(self, obj, info, name):
        rtype = info.get('type')
        funcname = rtype.pop('_gtorfunc')
        locl = getattr(obj, funcname, None)
        assert locl is not None, f'bad _gtorfunc=[{funcname}] for {obj} {info.get("name")}'
        args = rtype.get('args')
        assert args is None, f'gtors have no defined args funcname=[{funcname}] for {obj} {info.get("name")}'
        callsig = getCallSig(locl)
        # Assert the callsig for a stor has one argument
        callsig_args = [str(v).split('=')[0] for v in callsig.parameters.values()]
        assert len(callsig_args) == 0, f'gtor funcs must only have one argument for {obj} {info.get("name")}'

    def getLibDocs(self, lib=None):
        '''
        Get the docs for a Storm library, or all registered libraries.

        Args:
            lib: The Storm library to get docs for. If not specified, docs for
                 all registered libraries are returned.

        Notes:
            When called with no argument, the return value is a cached
            structure shared across callers and must not be mutated.

        Returns:
            list: A list of library documentation dictionaries.
        '''
        # Ensure type docs are loaded/verified.
        self.getTypeDocs()

        if lib is None:
            libdocs = self._libdocs
            if libdocs is not None:
                return libdocs

            libs = self.iterLibs()
            libs.sort(key=lambda x: x[0])
        else:
            libs = ((lib._storm_lib_path, lib),)

        # private libs (internal helper namespaces) are omitted from docs/help
        libs = [(path, slib) for (path, slib) in libs if not slib._storm_lib_private]

        docs = []
        for (sname, slib) in libs:
            sname = slib.__class__.__name__
            locs = []
            tdoc = {
                'desc': getDoc(slib, sname),
                'locals': locs,
                'path': ('lib',) + slib._storm_lib_path,
                'deprecated': slib._storm_lib_deprecation,
            }

            if slib._cortex_edition is not None:
                tdoc['edition'] = slib._cortex_edition

            for info in sorted(slib._storm_locals, key=lambda x: x.get('name')):
                info = s_msgpack.deepcopy(info)
                self._validateInfo(slib, info, sname)
                locs.append(info)

            docs.append(tdoc)

        for tdoc in docs:
            basepath = tdoc.get('path')
            assert basepath[0] == 'lib'
            locls = tdoc.get('locals')
            for info in locls:
                path = basepath + (info.get('name'),)
                ityp = info.get('type')
                if isinstance(ityp, str):
                    self.rtypes[path].add(ityp)
                    continue
                retv = ityp.get('returns')
                rtyp = retv.get('type')
                if isinstance(rtyp, (list, tuple)):
                    [self.rtypes[path].add(r) for r in rtyp]
                    continue
                self.rtypes[path].add(rtyp)

        for path, rtyps in self.rtypes.items():
            for rtyp in rtyps:
                if rtyp not in self.known_types and rtyp not in self.undefined_types:  # pragma: no cover
                    raise s_exc.NoSuchType(mesg=f'The return type {rtyp} for {path} is unknown.', type=rtyp)

        if lib is None:
            self._libdocs = docs

        return docs

    def getTypeDocs(self, styp=None):
        '''
        Get the docs for a Storm type, or all registered types.

        Args:
            styp: The name of the Storm type to get docs for. If not
                  specified, docs for all registered types are returned.

        Notes:
            When called with no argument, the return value is a cached
            structure shared across callers and must not be mutated.

        Returns:
            list: A list of type documentation dictionaries.
        '''
        # styp is reused below as the loop variable, so capture whether the
        # caller wants the full (cacheable) set before it gets shadowed.
        wantall = styp is None

        if wantall:
            typedocs = self._typedocs
            if typedocs is not None:
                return typedocs

            types = self.iterTypes()
            types.sort(key=lambda x: x[1]._storm_typename)
        else:
            types = [(k, v) for (k, v) in self.iterTypes() if styp == v._storm_typename]

        docs = []
        for (sname, styp) in types:
            locs = []
            tdoc = {
                'desc': getDoc(styp, sname),
                'locals': locs,
                'path': (styp._storm_typename,),
            }

            if styp._cortex_edition is not None:
                tdoc['edition'] = styp._cortex_edition

            for info in sorted(styp._storm_locals, key=lambda x: x.get('name')):
                info = s_msgpack.deepcopy(info)
                self._validateInfo(styp, info, sname)
                locs.append(info)

            docs.append(tdoc)

        for tdoc in docs:
            basepath = tdoc.get('path')
            assert len(basepath) == 1
            locls = tdoc.get('locals')
            for info in locls:
                path = basepath + (info.get('name'),)
                ityp = info.get('type')
                if isinstance(ityp, str):
                    self.rtypes[path].add(ityp)
                    continue
                retv = ityp.get('returns')
                rtyp = retv.get('type')
                if isinstance(rtyp, (list, tuple)):
                    [self.rtypes[path].add(r) for r in rtyp]
                    continue
                self.rtypes[path].add(rtyp)

        for path, rtyps in self.rtypes.items():
            for rtyp in rtyps:
                if rtyp not in self.known_types and rtyp not in self.undefined_types:  # pragma: no cover
                    raise s_exc.NoSuchType(mesg=f'The return type {rtyp} for {path} is unknown.', type=rtyp)

        if wantall:
            self._typedocs = docs

        return docs

registry = StormTypesRegistry()


def getDoc(obj, errstr):
    '''Helper to get __doc__'''
    doc = getattr(obj, '__doc__')
    if doc is None:
        doc = f'No doc for {errstr}'
        logger.warning(doc)
    return doc

def getCallSig(func) -> inspect.Signature:
    '''Get the callsig of a function, stripping self if present.'''
    callsig = inspect.signature(func)
    params = list(callsig.parameters.values())
    if params and params[0].name == 'self':
        callsig = callsig.replace(parameters=params[1:])
    return callsig


def stormfunc(readonly=False):
    def wrap(f):
        f._storm_readonly = readonly
        return f
    return wrap

def intify(x):

    if isinstance(x, str):

        x = x.lower()
        if x == 'true':
            return 1

        if x == 'false':
            return 0

        try:
            return int(x, 0)
        except ValueError as e:
            mesg = f'Failed to make an integer from "{x}".'
            raise s_exc.BadCast(mesg=mesg) from e

    try:
        return int(x)
    except Exception as e:
        mesg = f'Failed to make an integer from "{x}".'
        raise s_exc.BadCast(mesg=mesg) from e

async def kwarg_format(_text, **kwargs):
    '''
    Replaces instances curly-braced argument names in text with their values
    '''
    for name, valu in kwargs.items():
        temp = '{%s}' % (name,)
        _text = _text.replace(temp, await torepr(valu, usestr=True))

    return _text

class StormType:
    '''
    The base type for storm runtime value objects.
    '''
    _storm_locals = ()  # type: Any # To be overridden for deref constants that need documentation
    _ismutable = True
    _storm_typename = 'unknown'
    # The edition which provides this library or type, for one that is not part
    # of every Cortex. None ( the default ) means it is always available, and no
    # edition is recorded for it in generated docs or the Cortex APIs.
    _cortex_edition = None

    def __init__(self, path=None):
        self.path = path

        # ctors take no arguments and are intended to return Prim objects. This must be sync.
        # These are intended for delayed Prim object construction until they are needed.
        self.ctors = {}

        # stors are setter functions which take a single value for setting.
        # These are intended to act similar to python @setter decorators.
        self.stors = {}

        # gtors are getter functions which are called without arguments. This must be async.
        # These are intended as to act similar to python @property decorators.
        self.gtors = {}

        # Locals are intended for storing callable functions and constants.
        self.locls = {}

    def getObjLocals(self):
        '''
        Get the default list of key-value pairs which may be added to the object `.locls` dictionary.

        Returns:
            dict: A key/value pairs.
        '''
        return {}

    async def stormrepr(self):
        return self._storm_typename

    async def _storm_copy(self):
        mesg = f'Type ({self._storm_typename}) does not support being copied!'
        raise s_exc.BadArg(mesg=mesg)

    @stormfunc(readonly=True)
    async def setitem(self, name, valu):

        if not self.stors:
            mesg = f'{self.__class__.__name__} does not support assignment.'
            raise s_exc.StormRuntimeError(mesg=mesg)

        name = await tostr(name)

        stor = self.stors.get(name)
        if stor is None:
            mesg = f'Setting {name} is not supported on {self._storm_typename}.'
            raise s_exc.NoSuchName(name=name, mesg=mesg)

        if s_scope.get('runt').readonly and not getattr(stor, '_storm_readonly', False):
            mesg = f'Setting {name} on {self._storm_typename} is not marked readonly safe.'
            raise s_exc.IsReadOnly(mesg=mesg, name=name, valu=await torepr(valu, usestr=True))

        await s_coro.ornot(stor, valu)

    async def deref(self, name):
        name = await tostr(name)

        locl = self.locls.get(name, s_common.novalu)
        if locl is not s_common.novalu:
            return locl

        ctor = self.ctors.get(name)
        if ctor is not None:
            item = ctor(path=self.path)
            self.locls[name] = item
            return item

        valu = await self._derefGet(name)
        if valu is not s_common.novalu:
            return valu

        raise s_exc.NoSuchName(mesg=f'Cannot find name [{name}] on type {self._storm_typename}', name=name, styp=self.__class__.__name__)

    async def _derefGet(self, name):
        gtor = self.gtors.get(name)
        if gtor is None:
            return s_common.novalu
        return await gtor()

    def ismutable(self):
        return self._ismutable

class Lib(StormType):
    '''
    A collection of storm methods under a name
    '''
    _ismutable = False
    _storm_query = None
    _storm_typename = 'lib'
    _storm_lib_perms = ()
    _storm_lib_deprecation = None
    # when True the lib is omitted from generated docs and the help command
    # (e.g. internal helper namespaces mounted for reuse, not public API)
    _storm_lib_private = False

    def __init__(self, runt, name=()):
        StormType.__init__(self)
        self.runt = runt
        self.name = name
        self.auth = runt.view.core.auth
        self.addLibFuncs()

    def addLibFuncs(self):
        self.locls.update(self.getObjLocals())

    async def initLibAsync(self):

        if self._storm_query is not None:

            query = await self.runt.view.core.getStormQuery(self._storm_query)
            self.modrunt = await self.runt.getModRuntime(query)

            self.runt.onfini(self.modrunt)

            async for item in self.modrunt.execute():
                await asyncio.sleep(0)  # pragma: no cover

            for k, v in self.modrunt.vars.items():
                # Annotate the name and lib onto the callable
                # so that it can be inspected later.
                if callable(v) and v.__name__ == 'realfunc':
                    v._storm_runtime_lib = self
                    v._storm_runtime_lib_func = k
                    v._storm_funcpath = f'${".".join(("lib",) + self.name + (k,))}'

                self.locls[k] = v

    async def stormrepr(self):
        if '__module__' in self.locls:
            return f'Imported Module {".".join(self.name)}'
        return f'Library ${".".join(("lib",) + self.name)}'

    async def deref(self, name):

        name = await tostr(name)

        if name.startswith('__'):
            raise s_exc.StormRuntimeError(mesg=f'Cannot dereference private value [{name}]', name=name)

        try:
            return await StormType.deref(self, name)
        except s_exc.NoSuchName:
            pass

        path = self.name + (name,)

        slib = self.runt.view.core.getStormLib(path)
        if slib is None:
            raise s_exc.NoSuchName(mesg=f'Cannot find name [{name}]', name=name)

        ctor = slib[2].get('ctor', Lib)
        libinst = ctor(self.runt, name=path)

        await libinst.initLibAsync()

        return libinst

    async def dyncall(self, iden, todo, gatekeys=()):
        return await self.runt.dyncall(iden, todo, gatekeys=gatekeys)

    async def dyniter(self, iden, todo, gatekeys=()):
        async for item in self.runt.dyniter(iden, todo, gatekeys=gatekeys):
            yield item

class MethCtx:
    '''
    The context of a running Storm class method, which provides $self and $super.

    A MethCtx is attached to the sub runtime which runs the method body. A $self
    or $super reference is resolved by walking up the runtime tree from where
    the reference runs to the context of the method which declared it, so that
    only code written within the method may reach the members of the instance.
    '''
    __slots__ = ('obj', 'clss', 'methnode', 'active')

    def __init__(self, obj, clss, methnode):
        self.obj = obj
        self.clss = clss
        self.methnode = methnode
        self.active = False

    def activate(self, runt):
        # a generator method may be created while the instance is live and
        # iterated after it is finalized, so the body is guarded as it starts.
        self.obj.reqLive()
        runt.methctx = self
        self.active = True

class StormClass:
    '''
    A user defined Storm class declared with the "class" keyword.

    A StormClass is built once when the class definition executes. It holds the
    declared methods along with the argument defaults and the runtime they were
    declared in, so that a method body resolves outer variables lexically.

    Like a function, each method runs with the user and privileges of the
    runtime which declared it, whoever calls it. A method inherited from a
    class declared in an elevated module runs elevated, while a method a
    subclass declares runs with the privileges of the code declaring it.
    '''
    def __init__(self, name, base, meths, runt, rootquery):

        self.name = name
        self.base = base

        # the runtime which declared the class, whose bus tracks its instances
        self.runt = runt

        # instance type name, qualified so it can not collide with a built-in:
        # <module>.<name> from a module's own source, else <query>.<name>.
        modname = runt.getModName(rootquery)
        if modname is not None:
            self.typename = f'{modname}.{name}'
        else:
            self.typename = f'<query>.{name}'

        # the methods this class declares itself
        self.meths = meths

        # the flattened table of public methods: name -> (owner, astnode, argdefs, runt)
        # a __ prefixed method belongs to the class which declares it.
        self.lookup = {}
        if base is not None:
            self.lookup.update(base.lookup)

        for mname, (astnode, argdefs, runt) in meths.items():
            if not mname.startswith('__'):
                self.lookup[mname] = (self, astnode, argdefs, runt)

        # the nearest class in the chain which declares __storm_init()
        self.initowner = None
        if '__storm_init' in meths:
            self.initowner = self
        elif base is not None:
            self.initowner = base.initowner

        # whether an instance has a __storm_fini() chain to run when finalized
        self.hasfini = '__storm_fini' in meths or (base is not None and base.hasfini)

    def getMethod(self, name):
        '''
        Return the public method of the given name, which may be inherited.
        '''
        return self.lookup.get(name)

    def getPrivMeth(self, name):
        '''
        Return the private method of the given name declared by this class itself.
        '''
        if name in s_const.STORM_BUILTIN_METHODS:
            return None

        mdef = self.meths.get(name)
        if mdef is None:
            return None

        return (self,) + mdef

    def getInit(self):
        '''
        Return the __storm_init() declaration this class runs, which may be inherited.
        '''
        if self.initowner is None:
            return None

        return (self.initowner,) + self.initowner.meths['__storm_init']

    def getFiniMeths(self):
        '''
        Yield the __storm_fini() declarations for this class and its bases, most derived first.
        '''
        clss = self
        while clss is not None:

            mdef = clss.meths.get('__storm_fini')
            if mdef is not None:
                yield (clss,) + mdef

            clss = clss.base

    async def instance(self, args, kwargs):
        '''
        Construct an instance of this class and run its __storm_init() method.

        Construction only succeeds once the __storm_init() of every class in the
        chain has run. Once it does, an instance with a __storm_fini() chain is
        tracked by the bus of the runtime which declared the class, which
        finalizes it when torn down unless the instance was already finalized
        by an explicit call to fini().
        '''
        mdef = self.getInit()
        if mdef is None and (args or kwargs):
            mesg = f'{self.name}() takes no arguments because it declares no __storm_init() method.'
            raise s_exc.StormRuntimeError(mesg=mesg, name=self.name)

        obj = StormObject(self)

        try:

            if mdef is not None:
                await obj.callMethod(mdef, args, kwargs)

            # a subclass which catches a failed base __storm_init() may not continue
            # construction, so that the base's refusal can not be suppressed.
            if obj.initfail:
                names = ', '.join(sorted(clss.name for clss in obj.initfail))
                mesg = f'{self.name}() could not be constructed because an error occurred in __storm_init() of: {names}.'
                raise s_exc.StormRuntimeError(mesg=mesg, name=self.name)

            self._reqInitChain(obj)

        except Exception:
            # $self may have been handed out while under construction, so the
            # instance is made unusable rather than left partially initialized.
            obj.discard()
            raise

        obj.ready = True

        if self.hasfini:
            self.runt.bus.addStormObj(obj)

        return obj

    def _reqInitChain(self, obj):
        '''
        Raise if a __storm_init() in the chain did not run the one of the class it extends.
        '''
        clss = self
        while clss.base is not None:

            owner = clss.base.initowner
            if '__storm_init' in clss.meths and owner is not None and owner not in obj.initd:
                mesg = (f'{self.name}() could not be constructed because {clss.name}.__storm_init() '
                        f'did not call $super.__storm_init() to run {owner.name}.__storm_init().')
                raise s_exc.StormRuntimeError(mesg=mesg, name=self.name)

            clss = clss.base

class StormObject(StormType):
    '''
    An instance of a user defined Storm class.

    A private ( __ prefixed ) value may only be used through $self within a
    method of the class which set it. Each class in the chain has its own
    private values, so a class may neither read nor replace those of the
    classes it extends or which extend it.
    '''
    def __init__(self, clss):

        StormType.__init__(self)

        self.clss = clss

        # the runtime which declared our class, whose bus tracks us
        self.runt = clss.runt
        self.attrs = {}

        # the private values of each class in the chain: clss -> {name: valu}
        self.privs = {}

        self._storm_typename = clss.typename

        # the classes whose __storm_init() has completed or failed for this instance
        self.initd = set()
        self.initfail = set()

        # whether construction has completed, or failed and left us unusable
        self.ready = False
        self.discarded = False

        self.isfini = False
        self.finalizing = False

    def reqLive(self):
        if self.isfini:

            if self.discarded:
                mesg = f'The {self.clss.name} object could not be constructed and may not be used.'
            else:
                mesg = f'The {self.clss.name} object has been finalized and may no longer be used.'

            raise s_exc.StormRuntimeError(mesg=mesg, name=self.clss.name)

    def discard(self):
        '''
        Make an instance whose construction failed unusable, without finalizing it.
        '''
        self.isfini = True
        self.discarded = True
        self.attrs.clear()
        self.privs.clear()

    @stormfunc(readonly=True)
    async def _methFini(self):
        await self.fini()

    async def fini(self):
        '''
        Finalize the instance, running its __storm_fini() chain once.

        Each __storm_fini() in the chain runs, most derived first, even if a more
        derived one fails. A failure is reported as a warning.
        '''
        if self.isfini or self.finalizing:
            return

        # every __storm_init() in the chain must run before any __storm_fini()
        if not self.ready:
            mesg = f'The {self.clss.name} object may not be finalized while it is being constructed.'
            raise s_exc.StormRuntimeError(mesg=mesg, name=self.clss.name)

        self.finalizing = True

        try:
            self.runt.bus.popStormObj(self)

            for mdef in self.clss.getFiniMeths():
                try:
                    await self.callMethod(mdef, (), {})
                except Exception as e:
                    errmesg = s_exc.reprexc(e)
                    mesg = f'{mdef[0].name}.__storm_fini() failed for {self.clss.name} object: {errmesg}'
                    await self.runt.warn(mesg, log=False, name=mdef[0].name, err=e.__class__.__name__)

        finally:
            self.isfini = True
            self.attrs.clear()
            self.privs.clear()

    async def callMethod(self, mdef, args, kwargs):

        owner, astnode, argdefs, runt = mdef

        # the method runs with the class which declared it, so that an inherited
        # method dispatches from where it was written rather than from the
        # instance class, and reaches only the private methods of that class.
        ctx = MethCtx(self, owner, astnode)

        funcpath = f'{self.clss.name}.{astnode.name}'

        if astnode.name == '__storm_init':
            return await self._callInit(owner, astnode, argdefs, runt, args, kwargs, funcpath, ctx)

        return await astnode.callfunc(runt, argdefs, args, kwargs, funcpath, methctx=ctx)

    async def _callInit(self, owner, astnode, argdefs, runt, args, kwargs, funcpath, ctx):

        # each __storm_init() runs at most once for an instance, and one which
        # failed may not be retried.
        if owner in self.initfail:
            mesg = f'{owner.name}.__storm_init() failed for this {self.clss.name} object and may not be retried.'
            raise s_exc.StormRuntimeError(mesg=mesg, name=owner.name)

        if owner in self.initd:
            mesg = f'{owner.name}.__storm_init() has already run for this {self.clss.name} object.'
            raise s_exc.StormRuntimeError(mesg=mesg, name=owner.name)

        try:
            retn = await astnode.callfunc(runt, argdefs, args, kwargs, funcpath, methctx=ctx)
        except Exception:
            # a failed __storm_init() is recorded so that a subclass which catches
            # the error can neither retry it nor finish construction.
            self.initfail.add(owner)
            raise

        self.initd.add(owner)
        return retn

    def bindMethod(self, name, mdef):

        @stormfunc(readonly=True)
        async def realmeth(*args, **kwargs):
            # a method taken by reference may be called after we are finalized
            self.reqLive()
            return await self.callMethod(mdef, args, kwargs)

        realmeth._storm_funcpath = f'{self.clss.name}.{name}'
        return realmeth

    async def deref(self, name):

        name = await tostr(name)

        if name.startswith('__'):
            mesg = f'Cannot dereference private value [{name}] on object of type {self.clss.name}.'
            raise s_exc.StormRuntimeError(mesg=mesg, name=name)

        return self._derefPublic(self.clss, name)

    @stormfunc(readonly=True)
    async def setitem(self, name, valu):

        name = await tostr(name)

        if name.startswith('__'):
            mesg = f'Cannot set private value [{name}] on object of type {self.clss.name}.'
            raise s_exc.StormRuntimeError(mesg=mesg, name=name)

        self._setAttr(self.clss, name, valu)

    def _derefPublic(self, clss, name):

        # fini() may be called on an instance which is already finalized
        if name == 'fini':
            return self._methFini

        self.reqLive()

        # a method is found before a value, and the method table is the one of
        # the given class, so that a base class method calling a method through
        # $self runs its own declaration rather than an override.
        mdef = clss.getMethod(name)
        if mdef is not None:
            return self.bindMethod(name, mdef)

        valu = self.attrs.get(name, s_common.novalu)
        if valu is not s_common.novalu:
            return valu

        mesg = f'Cannot find name [{name}] on object of type {self.clss.name}.'
        raise s_exc.NoSuchName(mesg=mesg, name=name)

    def _setAttr(self, clss, name, valu, privs=None):
        '''
        Set a value on the instance. Every path which sets one comes through here,
        so that the names reserved for Storm built-ins are denied in one place.

        A private value is set in privs, the private values of the class clss.
        '''
        self.reqLive()

        if name.startswith(s_const.STORM_BUILTIN_PREFIX):
            mesg = f'The {s_const.STORM_BUILTIN_PREFIX} prefix is reserved for Storm built-in methods: {name}'
            raise s_exc.BadArg(mesg=mesg, name=name)

        if name in s_const.STORM_RESERVED_NAMES:
            mesg = f'The name {name} is reserved for the Storm built-in {name}() method.'
            raise s_exc.BadArg(mesg=mesg, name=name)

        # no value may take the name of a method, including a public method
        # which is only declared by a subclass of the class setting it.
        if self.clss.getMethod(name) is not None or name in clss.meths:
            mesg = f'Cannot set [{name}] on object of type {self.clss.name} because it is a method.'
            raise s_exc.StormRuntimeError(mesg=mesg, name=name)

        if privs is not None:
            privs[name] = valu
            return

        self.attrs[name] = valu

    def _reqLitPriv(self, ctx, name, islit):

        if not islit:
            mesg = (f'Private member [{name}] of {ctx.clss.name} may only be used by a literal name, '
                    f'such as $self.{name}.')
            raise s_exc.StormRuntimeError(mesg=mesg, name=name)

    async def derefSelf(self, ctx, name, iscall, islit):
        '''
        Dereference a member through $self within a method of the class ctx.clss.
        '''
        if not name.startswith('__'):
            return self._derefPublic(ctx.clss, name)

        self._reqLitPriv(ctx, name, islit)

        mdef = ctx.clss.getPrivMeth(name)
        if mdef is not None:

            if not iscall:
                mesg = f'Private method {ctx.clss.name}.{name}() may only be called.'
                raise s_exc.StormRuntimeError(mesg=mesg, name=name)

            return self.bindMethod(name, mdef)

        if (privs := self.privs.get(ctx.clss)) is not None:
            valu = privs.get(name, s_common.novalu)
            if valu is not s_common.novalu:
                return valu

        mesg = f'Cannot find name [{name}] on object of type {self.clss.name}.'
        raise s_exc.NoSuchName(mesg=mesg, name=name)

    async def setSelf(self, ctx, name, valu, islit):
        '''
        Set a member through $self within a method of the class ctx.clss.
        '''
        if not name.startswith('__'):
            self._setAttr(ctx.clss, name, valu)
            return

        self._reqLitPriv(ctx, name, islit)
        self._setAttr(ctx.clss, name, valu, privs=self.privs.setdefault(ctx.clss, {}))

    async def derefSuper(self, ctx, name, superinit):
        '''
        Dereference a method of the base class through $super within a method of ctx.clss.
        '''
        base = ctx.clss.base

        if superinit:

            mdef = base.getInit()
            if mdef is None:
                mesg = f'{base.name} declares no __storm_init() method to call through $super.'
                raise s_exc.NoSuchName(mesg=mesg, name=name)

            return self.bindMethod(name, mdef)

        if name.startswith('__'):
            mesg = f'Cannot dereference private value [{name}] of {base.name} through $super.'
            raise s_exc.StormRuntimeError(mesg=mesg, name=name)

        mdef = base.getMethod(name)
        if mdef is not None:
            return self.bindMethod(name, mdef)

        mesg = f'Cannot find method [{name}] on {base.name}.'
        raise s_exc.NoSuchName(mesg=mesg, name=name)

    async def stormrepr(self):
        return f'{self.clss.name} object'

@registry.registerLib
class LibDmon(Lib):
    '''
    A Storm Library for interacting with StormDmons.
    '''
    _storm_locals = (
        {'name': 'add', 'desc': '''
        Add a Storm Dmon to the Cortex.

        Examples:
            Add a dmon that executes a query::

                $lib.dmon.add(${ myquery }, name='example dmon')
                ''',
         'type': {'type': 'function', '_funcname': '_libDmonAdd',
                  'args': (
                      {'name': 'text', 'type': ['str', 'storm:query'],
                       'desc': 'The Storm query to execute in the Dmon loop.'},
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the Dmon.', 'default': 'noname'},
                      {'name': 'ddef', 'type': 'dict', 'desc': 'Additional daemon definition fields. ', 'default': None},
                  ),
                  'returns': {'type': 'dict', 'desc': 'A Storm Dmon definition dict.'}}},
        {'name': 'get', 'desc': 'Get a Storm Dmon definition by iden.',
         'type': {'type': 'function', '_funcname': '_libDmonGet',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden of the Storm Dmon to get.'},
                  ),
                  'returns': {'type': 'dict', 'desc': 'A Storm Dmon definition dict.', }}},
        {'name': 'del', 'desc': 'Delete a Storm Dmon by iden.',
         'type': {'type': 'function', '_funcname': '_libDmonDel',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden of the Storm Dmon to delete.'},
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'log', 'desc': 'Get the messages from a Storm Dmon.',
         'type': {'type': 'function', '_funcname': '_libDmonLog',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden of the Storm Dmon to get logs for.'},
                  ),
                  'returns': {'type': 'list', 'desc': 'A list of messages from the StormDmon.'}}},
        {'name': 'list', 'desc': 'Get a list of Storm Dmons.',
         'type': {
             'type': 'function', '_funcname': '_libDmonList',
             'returns': {'type': 'list', 'desc': 'A list of Storm Dmon definitions.'}}},
        {'name': 'bump', 'desc': 'Restart the Dmon.',
         'type': {'type': 'function', '_funcname': '_libDmonBump',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden of the Storm Dmon to restart.'},
                  ),
                  'returns': {'type': 'boolean',
                              'desc': 'True if the Dmon is restarted; False if the iden does not exist or the Dmon is disabled.'}}},
        {'name': 'stop', 'desc': 'Stop a Storm Dmon.',
         'type': {'type': 'function', '_funcname': '_libDmonStop',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden of the Storm Dmon to stop.'},
                  ),
                  'returns': {'type': 'boolean',
                              'desc': '`(true)` unless the dmon does not exist or was already stopped.'}}},
        {'name': 'start', 'desc': 'Start a storm dmon.',
         'type': {'type': 'function', '_funcname': '_libDmonStart',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden of the Storm Dmon to start.'},
                  ),
                  'returns': {'type': 'boolean',
                              'desc': '`(true)` unless the dmon does not exist or was already started.'}}},
    )
    _storm_lib_path = ('dmon',)

    def getObjLocals(self):
        return {
            'add': self._libDmonAdd,
            'get': self._libDmonGet,
            'del': self._libDmonDel,
            'log': self._libDmonLog,
            'list': self._libDmonList,
            'bump': self._libDmonBump,
            'stop': self._libDmonStop,
            'start': self._libDmonStart,
        }

    async def _libDmonDel(self, iden):
        dmon = await self.runt.view.core.getStormDmon(iden)
        if dmon is None:
            mesg = f'No storm dmon with iden: {iden}'
            raise s_exc.NoSuchIden(mesg=mesg)

        if dmon.get('user') != self.runt.user.iden:
            self.runt.confirm(('dmon', 'del', iden))

        await self.runt.view.core.delStormDmon(iden)

    @stormfunc(readonly=True)
    async def _libDmonGet(self, iden):
        return await self.runt.view.core.getStormDmon(iden)

    @stormfunc(readonly=True)
    async def _libDmonList(self):
        ddefs = await self.runt.view.core.getStormDmons()
        retn = []
        for ddef in ddefs:
            viewiden = ddef.get('stormopts', {}).get('view')
            if self.runt.allowed(('view', 'read'), gateiden=viewiden):
                retn.append(ddef)
        return retn

    @stormfunc(readonly=True)
    async def _libDmonLog(self, iden):
        self.runt.confirm(('dmon', 'log'))
        return await self.runt.view.core.getStormDmonLog(iden)

    async def _libDmonAdd(self, text, name='noname', ddef=None):

        varz = {}

        # closure style capture of runtime and query vars
        if isinstance(text, Query):
            varz.update(await toprim(text.varz))

        varz.update(await toprim(self.runt.vars))

        varz = s_msgpack.getvars(varz)

        text = await tostr(text)
        ddef = await toprim(ddef)

        if ddef is None:
            ddef = {}

        ddef.pop('view', None)

        stormopts = ddef.get('stormopts')
        viewiden = None
        if stormopts is not None:
            viewiden = stormopts.get('view')
        if viewiden is not None:
            viewiden = await tostr(viewiden)
            view = self.runt.view.core.reqView(viewiden)
        else:
            viewiden = self.runt.view.iden

        self.runt.confirm(('dmon', 'add'), gateiden=viewiden)

        opts = {'vars': varz, 'view': viewiden}

        ddef['name'] = name
        ddef['user'] = self.runt.user.iden
        ddef['storm'] = text
        ddef['stormopts'] = opts

        ddef.setdefault('enabled', True)

        return await self.runt.view.core.addStormDmon(ddef)

    async def _libDmonBump(self, iden):
        iden = await tostr(iden)

        ddef = await self.runt.view.core.getStormDmon(iden)
        if ddef is None:
            return False

        viewiden = ddef['stormopts']['view']
        self.runt.confirm(('dmon', 'add'), gateiden=viewiden)

        return await self.runt.view.core.bumpStormDmon(iden)

    async def _libDmonStop(self, iden):
        iden = await tostr(iden)

        ddef = await self.runt.view.core.getStormDmon(iden)
        if ddef is None:
            return False

        viewiden = ddef['stormopts']['view']
        self.runt.confirm(('dmon', 'add'), gateiden=viewiden)

        return await self.runt.view.core.disableStormDmon(iden)

    async def _libDmonStart(self, iden):
        iden = await tostr(iden)

        ddef = await self.runt.view.core.getStormDmon(iden)
        if ddef is None:
            return False

        viewiden = ddef['stormopts']['view']
        self.runt.confirm(('dmon', 'add'), gateiden=viewiden)

        return await self.runt.view.core.enableStormDmon(iden)

@registry.registerLib
class LibService(Lib):
    '''
    A Storm Library for interacting with Storm Services.
    '''
    _storm_locals = (
        {'name': 'add', 'desc': 'Add a Storm Service to the Cortex.',
         'type': {'type': 'function', '_funcname': '_libSvcAdd',
                  'args': (
                      {'name': 'name', 'type': 'str',
                       'desc': 'The cell type name of the Storm Service to add.', },
                      {'name': 'url', 'type': 'str', 'desc': 'The Telepath URL to the Storm Service.', },
                  ),
                  'returns': {'type': 'dict', 'desc': 'The Storm Service definition.', }}},
        {'name': 'del', 'desc': 'Remove a Storm Service from the Cortex.',
         'type': {'type': 'function', '_funcname': '_libSvcDel',
                  'args': (
                      {'name': 'name', 'type': 'str',
                       'desc': 'The cell type name of the service to remove.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'get', 'desc': 'Get a Storm Service definition.',
         'type': {'type': 'function', '_funcname': '_libSvcGet',
                  'args': (
                      {'name': 'name', 'type': 'str',
                       'desc': 'The cell type name of the service to get the definition for.', },
                  ),
                  'returns': {'type': 'dict', 'desc': 'A Storm Service definition.', }}},
        {'name': 'has', 'desc': 'Check if a Storm Service is available in the Cortex.',
         'type': {'type': 'function', '_funcname': '_libSvcHas',
                  'args': (
                      {'name': 'name', 'type': 'str',
                       'desc': 'The cell type name of the service to check for the existence of.', },
                  ),
                  'returns': {'type': 'boolean',
                              'desc': 'True if the service exists in the Cortex, False if it does not.', }}},
        {'name': 'list',
         'desc': '''
            List the Storm Service definitions for the Cortex.

            Notes:
                The definition dictionaries have an additional `ready` key added to them to
                indicate if the Cortex is currently connected to the Storm Service or not.
            ''',
         'type': {'type': 'function', '_funcname': '_libSvcList',
                  'returns': {'type': 'list', 'desc': 'A list of Storm Service definitions.', }}},
        {'name': 'wait', 'desc': '''
        Wait for a given service to be ready.

        Notes:
            If a timeout value is not specified, this will block a Storm query until the service is available.
        ''',
         'type': {'type': 'function', '_funcname': '_libSvcWait',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name, or iden, of the service to wait for.', },
                      {'name': 'timeout', 'type': 'int', 'desc': 'Number of seconds to wait for the service.',
                       'default': None, }
                  ),
                  'returns': {'type': 'boolean', 'desc': 'Returns true if the service is available, false on a '
                                                         'timeout waiting for the service to be ready.', }}},
    )
    _storm_lib_perms = (
        {'perm': ('service',), 'gate': 'cortex',
            'desc': 'Controls all service permissions.'},
        {'perm': ('service', 'add'), 'gate': 'cortex',
            'desc': 'Controls the ability to add a Storm Service to the Cortex.'},
        {'perm': ('service', 'del'), 'gate': 'cortex',
            'desc': 'Controls the ability to delete a Storm Service from the Cortex'},
        {'perm': ('service', 'get'), 'gate': 'cortex',
            'desc': 'Controls the ability to get the Service object for any Storm Service.'},
        {'perm': ('service', 'list'), 'gate': 'cortex',
         'desc': 'Controls the ability to list all available Storm Services and their service definitions.'},
    )
    _storm_lib_path = ('service',)

    def getObjLocals(self):
        return {
            'add': self._libSvcAdd,
            'del': self._libSvcDel,
            'get': self._libSvcGet,
            'has': self._libSvcHas,
            'list': self._libSvcList,
            'wait': self._libSvcWait,
        }

    async def _libSvcAdd(self, name, url):
        name = await tostr(name)
        url = await tostr(url)

        self.runt.confirm(('service', 'add'))
        sdef = {
            'name': name,
            'url': url,
        }
        return await self.runt.view.core.addStormSvc(sdef)

    async def _libSvcDel(self, name):
        self.runt.confirm(('service', 'del'))
        return await self.runt.view.core.delStormSvc(name)

    @stormfunc(readonly=True)
    async def _libSvcGet(self, name):
        ssvc = self.runt.view.core.getStormSvc(name)
        if ssvc is None:
            mesg = f'No service with name: {name}'
            raise s_exc.NoSuchName(mesg=mesg)
        self.runt.confirm(('service', 'get'))
        return Service(self.runt, ssvc)

    @stormfunc(readonly=True)
    async def _libSvcHas(self, name):
        ssvc = self.runt.view.core.getStormSvc(name)
        if ssvc is None:
            return False
        return True

    @stormfunc(readonly=True)
    async def _libSvcList(self):
        self.runt.confirm(('service', 'list'))
        retn = []

        for ssvc in self.runt.view.core.getStormSvcs():
            sdef = dict(ssvc.sdef)
            sdef['ready'] = ssvc.svcready.is_set()
            sdef['svcvers'] = ssvc.svcvers
            retn.append(sdef)

        return retn

    @stormfunc(readonly=True)
    async def _libSvcWait(self, name, timeout=None):
        name = await tostr(name)
        timeout = await toint(timeout, noneok=True)
        ssvc = self.runt.view.core.getStormSvc(name)
        if ssvc is None:
            mesg = f'No service with name: {name}'
            raise s_exc.NoSuchName(mesg=mesg, name=name)
        self.runt.confirm(('service', 'get'))

        return await self.runt.view.core.waitStormSvc(name, timeout=timeout)

@registry.registerLib
class LibTags(Lib):
    '''
    Storm utility functions for tags.
    '''
    _storm_lib_path = ('tags',)

    _storm_locals = (
        {'name': 'prefix', 'desc': '''
            Normalize and prefix a list of syn:tag:part values so they can be applied.

            Examples:
                Add tag prefixes and then use them to tag nodes::

                    $tags = $lib.tags.prefix($result.tags, vtx.visi)
                    { for $tag in $tags { [ +#$tag ] } }

         ''',
         'type': {'type': 'function', '_funcname': 'prefix',
                  'args': (
                      {'name': 'names', 'type': 'list',
                       'desc': 'A list of syn:tag:part values to normalize and prefix. '
                               'If `(null)`, this is a no-op and an empty list is returned.'},
                      {'name': 'prefix', 'type': 'str', 'desc': 'The string prefix to add to the syn:tag:part values.'},
                      {'name': 'ispart', 'type': 'boolean', 'default': False,
                       'desc': 'Whether the names have already been normalized. Normalization will be skipped if set to true.'},
                  ),
                  'returns': {'type': 'list', 'desc': 'A list of normalized and prefixed syn:tag values.', }}},
    )

    def getObjLocals(self):
        return {
            'prefix': self.prefix,
        }

    @stormfunc(readonly=True)
    async def prefix(self, names, prefix, ispart=False):

        prefix = await tostr(prefix)
        ispart = await tobool(ispart)
        tagpart = self.runt.view.core.model.type('syn:tag:part')

        retn = []
        async for part in toiter(names, noneok=True):
            if not ispart:
                try:
                    partnorm = (await tagpart.norm(part))[0]
                    retn.append(f'{prefix}.{partnorm}')
                except s_exc.BadTypeValu:
                    pass
            else:
                retn.append(f'{prefix}.{part}')

        return retn

@registry.registerLib
class LibBase(Lib):
    '''
    The Base Storm Library. This mainly contains utility functionality.
    '''
    _storm_lib_path = ()

    _storm_locals = (
        {'name': 'len', 'desc': '''
            Get the length of a item.

            This could represent the size of a string, or the number of keys in
            a dictionary, or the number of elements in an array. It may also be used
            to iterate an emitter or yield function and count the total.''',
         'type': {'type': 'function', '_funcname': '_len',
                  'args': (
                      {'name': 'item', 'desc': 'The item to get the length of.', 'type': 'prim', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The length of the item.', }}},
        {'name': 'min', 'desc': 'Get the minimum value in a list of arguments.',
         'type': {'type': 'function', '_funcname': '_min',
                  'args': (
                      {'name': '*args', 'type': 'any', 'desc': 'List of arguments to evaluate.', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The smallest argument.', }}},
        {'name': 'max', 'desc': 'Get the maximum value in a list of arguments.',
         'type': {'type': 'function', '_funcname': '_max',
                  'args': (
                      {'name': '*args', 'type': 'any', 'desc': 'List of arguments to evaluate.', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The largest argument.', }}},
        {'name': 'set', 'desc': 'Get a Storm Set object.',
         'type': {'type': 'function', '_funcname': '_set',
                  'args': (
                      {'name': '*vals', 'type': 'any', 'desc': 'Initial values to place in the set.', },
                  ),
                  'returns': {'type': 'set', 'desc': 'The new set.', }}},
        {'name': 'exit', 'desc': 'Cause a Storm Runtime to stop running.',
         'type': {'type': 'function', '_funcname': '_exit',
                  'args': (
                      {'name': 'mesg', 'type': 'str', 'desc': 'Optional string to warn.', 'default': None, },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'guid', 'desc': 'Get a random guid, or generate a guid from the arguments.',
         'type': {'type': 'function', '_funcname': '_guid',
                  'args': (
                      {'name': '*args', 'type': 'prim', 'desc': 'Arguments which are hashed to create a guid.', },
                      {'name': 'valu', 'type': 'prim', 'default': '$lib.undef',
                       'desc': 'Create a guid from a single value (no positional arguments can be specified).', },
                  ),
                  'returns': {'type': 'str', 'desc': 'A guid.', }}},
        {'name': 'fire', 'desc': '''
            Fire an event onto the runtime.

            Notes:
                This fires events as `storm:fire` event types. The name of the event is placed into a `type` key,
                and any additional keyword arguments are added to a dictionary under the `data` key.

            Examples:
                Fire an event called `demo` with some data::

                    storm> $foo='bar' $lib.fire('demo', foo=$foo, knight='ni')
                    ...
                    ('storm:fire', {'type': 'demo', 'data': {'foo': 'bar', 'knight': 'ni'}})
                    ...
            ''',
         'type': {'type': 'function', '_funcname': '_fire',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the event to fire.', },
                      {'name': '**info', 'type': 'any',
                       'desc': 'Additional keyword arguments containing data to add to the event.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'raise', 'desc': 'Raise an exception in the storm runtime.',
         'type': {'type': 'function', '_funcname': '_raise',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the error condition to raise.', },
                      {'name': 'mesg', 'type': 'str', 'desc': 'A friendly description of the specific error.', },
                      {'name': '**info', 'type': 'any', 'desc': 'Additional metadata to include in the exception.', },
                  ),
                  'returns': {'type': 'null', 'desc': 'This function does not return.', }}},
        {'name': 'undef', 'desc': '''
            This constant can be used to unset variables and derefs.

            Examples:
                Unset the variable $foo::

                    $foo = $lib.undef

                Remove a dictionary key bar::

                    $foo.bar = $lib.undef

                Remove a list index of 0::

                    $foo.0 = $lib.undef
            ''',
            'type': 'undef', },
        {'name': 'cast', 'desc': 'Normalize a value as a Synapse Data Model Type.',
         'type': {'type': 'function', '_funcname': '_cast',
                  'args': (
                      {'name': 'name', 'type': 'str',
                       'desc': 'The name of the model type to normalize the value as.', },
                      {'name': 'valu', 'type': 'any', 'desc': 'The value to normalize.', },
                  ),
                  'returns': {'type': 'prim', 'desc': 'The normalized value.', }}},
        {'name': 'warn',
         'desc': '''
            Print a warning message to the runtime.

            Notes:
                Arbitrary objects can be warned as well. They will have their Python __repr()__ printed.
            ''',
         'type': {'type': 'function', '_funcname': '_warn',
                  'args': (
                      {'name': 'mesg', 'type': 'str', 'desc': 'String to warn.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'print', 'desc': '''
            Print a message to the runtime.

            Examples:
                Print a simple string::

                    storm> $lib.print("Hello world!")
                    Hello world!

                Format and print string based on variables::

                    storm> $d=({"key1": (1), "key2": "two"})
                         for ($key, $value) in $d { $lib.print(`{$key} => {$value}`) }
                    key1 => 1
                    key2 => two

                Use values off of a node to format and print string::

                    storm> inet:ip:asn
                         $lib.print(`node: {$node.ndef}, asn: {:asn}`) | spin
                    node: ('inet:ip', 16909060), asn: 1138

            Notes:
                Arbitrary objects can be printed as well. They will have their Python __repr()__ printed.

            ''',
         'type': {'type': 'function', '_funcname': '_print',
                  'args': (
                      {'name': 'mesg', 'type': 'str', 'desc': 'String to print.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'range', 'desc': '''
        Generate a range of integers.

        Examples:
            Generate a sequence of integers based on the size of an array::

                storm> $a=(foo,bar,(2)) for $i in $lib.range($lib.len($a)) {$lib.fire('test', indx=$i, valu=$a.$i)}
                Executing query at 2021/03/22 19:25:48.835
                ('storm:fire', {'type': 'test', 'data': {'index': 0, 'valu': 'foo'}})
                ('storm:fire', {'type': 'test', 'data': {'index': 1, 'valu': 'bar'}})
                ('storm:fire', {'type': 'test', 'data': {'index': 2, 'valu': 2}})

        Notes:
            The range behavior is the same as the Python3 `range()` builtin Sequence type.
        ''',
         'type': {'type': 'function', '_funcname': '_range',
                  'args': (
                      {'name': 'stop', 'type': 'int', 'desc': 'The value to stop at.', },
                      {'name': 'start', 'type': 'int', 'desc': 'The value to start at.', 'default': None, },
                      {'name': 'step', 'type': 'int', 'desc': 'The range step size.', 'default': None, },
                  ),
                  'returns': {'name': 'Yields', 'type': 'int', 'desc': 'The sequence of integers.'}}},
        {'name': 'pprint', 'desc': 'The pprint API should not be considered a stable interface.',
         'type': {'type': 'function', '_funcname': '_pprint',
                  'args': (
                      {'name': 'item', 'type': 'any', 'desc': 'Item to pprint', },
                      {'name': 'prefix', 'type': 'str', 'desc': 'Line prefix.', 'default': '', },
                      {'name': 'clamp', 'type': 'int', 'desc': 'Line clamping length.', 'default': None, },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'sorted', 'desc': 'Yield sorted values.',
         'type': {'type': 'function', '_funcname': '_sorted',
                  'args': (
                      {'name': 'valu', 'type': 'any', 'desc': 'An iterable object to sort.', },
                      {'name': 'reverse', 'type': 'boolean', 'desc': 'Reverse the sort order.',
                       'default': False},
                  ),
                  'returns': {'name': 'Yields', 'type': 'any', 'desc': 'Yields the sorted output.', }}},
        {'name': 'import', 'desc': 'Import a Storm module.',
         'type': {'type': 'function', '_funcname': '_libBaseImport',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'Name of the module to import.', },
                      {'name': 'debug', 'type': 'boolean', 'default': False,
                       'desc': 'Enable debugging in the module.'},
                      {'name': 'reqvers', 'type': 'str', 'default': None,
                       'desc': 'Version requirement for the imported module.', },
                  ),
                  'returns': {'type': 'lib',
                              'desc': 'A `lib` instance representing the imported package.', }}},

        {'name': 'trycast', 'desc': '''
            Attempt to normalize a value and return status and the normalized value.

            Examples:
                Do something if the value is a valid IPV4::

                    ($ok, $ipv4) = $lib.trycast(inet:ip, 1.2.3.4)
                    if $ok { $dostuff($ipv4) }
         ''',
         'type': {'type': 'function', '_funcname': 'trycast',
                  'args': (
                      {'name': 'name', 'type': 'str',
                       'desc': 'The name of the model type to normalize the value as.', },
                      {'name': 'valu', 'type': 'any', 'desc': 'The value to normalize.', },
                  ),
                  'returns': {'type': 'list',
                              'desc': 'A list of (<boolean>, <prim>) for status and normalized value.', }}},
        {'name': 'repr', 'desc': '''
            Attempt to convert a system mode value to a display mode string.

            Examples:
                Print the Synapse user name for an iden::

                    $lib.print($lib.repr(syn:user, $iden))

         ''',
         'type': {'type': 'function', '_funcname': '_repr',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the model type.'},
                      {'name': 'valu', 'type': 'any', 'desc': 'The value to convert.'},
                  ),
                  'returns': {'type': 'str', 'desc': 'A display mode representation of the value.'}}},

        {'name': 'debug', 'desc': '''
            True if the current runtime has debugging enabled.

            Note:
                The debug state is inherited by sub-runtimes at instantiation time.  Any
                changes to a runtime's debug state do not percolate automatically.

            Examples:
                Check if the runtime is in debug and print a message::

                    if $lib.debug {
                        $lib.print('Doing stuff!')
                    }

                Update the current runtime to enable debugging::

                    $lib.debug = (true)''',
         'type': {
             'type': ['gtor', 'stor'],
             '_storfunc': '_setRuntDebug',
             '_gtorfunc': '_getRuntDebug',
             'returns': {'type': 'boolean'}}},

        {'name': 'copy', 'desc': '''
            Create and return a deep copy of the given storm object.

            Note:
                This is currently limited to msgpack compatible primitives and Node, NodeRef, or Vault objects.

            Examples:
                Make a copy of a list or dict::

                    $copy = $lib.copy($item)
         ''',
         'type': {'type': 'function', '_funcname': '_copy',
                  'args': (
                      {'name': 'item', 'type': 'prim',
                       'desc': 'The item to make a copy of.', },
                  ),
                  'returns': {'type': 'prim',
                              'desc': 'A deep copy of the object.', }}},
    )

    _storm_lib_perms = (
        {'perm': ('globals',), 'gate': 'cortex',
            'desc': 'Used to control all operations for global variables.'},

        {'perm': ('globals', 'get'), 'gate': 'cortex',
            'desc': 'Used to control read access to all global variables.'},
        {'perm': ('globals', 'get', '<varname>'), 'gate': 'cortex',
            'desc': 'Used to control read access to a specific global variable.'},

        {'perm': ('globals', 'set'), 'gate': 'cortex',
            'desc': 'Used to control edit access to all global variables.'},
        {'perm': ('globals', 'set', '<varname>'), 'gate': 'cortex',
            'desc': 'Used to control edit access to a specific global variable.'},

        {'perm': ('globals', 'del'), 'gate': 'cortex',
            'desc': 'Used to control delete access to all global variables.'},
        {'perm': ('globals', 'del', '<varname>'), 'gate': 'cortex',
            'desc': 'Used to control delete access to a specific global variable.'},
    )

    def __init__(self, runt, name=()):
        Lib.__init__(self, runt, name=name)
        self.stors['debug'] = self._setRuntDebug
        self.gtors['debug'] = self._getRuntDebug

        self.ctors.update({
            'env': self._ctorEnvVars,
            'vars': self._ctorRuntVars,
            'globals': self._ctorGlobalVars,
        })

    async def _getRuntDebug(self):
        return self.runt.debug

    @stormfunc(readonly=True)
    async def _setRuntDebug(self, debug):
        self.runt.debug = await tobool(debug)

    def getObjLocals(self):
        return {
            'len': self._len,
            'min': self._min,
            'max': self._max,
            'set': self._set,
            'copy': self._copy,
            'exit': self._exit,
            'guid': self._guid,
            'fire': self._fire,
            'undef': undef,
            'cast': self._cast,
            'repr': self._repr,
            'warn': self._warn,
            'print': self._print,
            'raise': self._raise,
            'range': self._range,
            'pprint': self._pprint,
            'sorted': self._sorted,
            'import': self._libBaseImport,
            'trycast': self.trycast,
        }

    @stormfunc(readonly=True)
    async def _libBaseImport(self, name, debug=False, reqvers=None):

        name = await tostr(name)
        debug = await tobool(debug)
        reqvers = await tostr(reqvers, noneok=True)

        mdef = await self.runt.view.core.getStormMod(name, reqvers=reqvers)
        if mdef is None:
            mesg = f'No storm module named {name} matching version requirement {reqvers}'
            raise s_exc.NoSuchName(mesg=mesg, name=name, reqvers=reqvers)

        modconf = mdef.get('modconf')

        query = await self.runt.view.core.getStormQueryForDef(mdef)

        asroot = self.runt.asroot

        rootperms = mdef.get('asroot:perms')
        if rootperms is not None:

            for perm in rootperms:
                if self.runt.allowed(perm):
                    asroot = True
                    break

            if not asroot:
                permtext = ' or '.join(('.'.join(p) for p in rootperms))

                match mdef.get('asroot:ondeny:import', 'deny'):
                    case 'allow':
                        pass
                    case 'warn':
                        mesg = f'Module ({name}) permissions will not be elevated. Missing permission: {permtext}.'
                        await self.runt.warnonce(mesg, log=False)
                    case _:
                        mesg = f'Module ({name}) requires permission: {permtext}'
                        raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        modr = await self.runt.getModRuntime(query, opts={'vars': {'modconf': toReadOnly(modconf)}})
        modr.asroot = asroot
        modr.modname = name

        if debug:
            modr.debug = debug

        self.runt.onfini(modr)

        async for item in modr.execute():
            await asyncio.sleep(0)  # pragma: no cover

        modlib = Lib(modr)
        modlib.locls.update(modr.vars)
        modlib.locls['__module__'] = mdef
        modlib.name = (name,)

        return modlib

    @stormfunc(readonly=True)
    async def _copy(self, item):
        return await stormcopy(item)

    def _reqTypeByName(self, name):
        typeitem = self.runt.view.core.model.type(name)
        if typeitem is not None:
            return typeitem

        # If a type cannot be found for the form, see if name is a property
        # that has a type we can use
        propitem = self.runt.view.core.model.prop(name)
        if propitem is not None:
            return propitem.type

        mesg = f'No type or prop found for name {name}.'
        raise s_exc.NoSuchType(mesg=mesg)

    @stormfunc(readonly=True)
    async def _cast(self, name, valu):
        name = await toprim(name)
        valu = await tostor(valu)

        typeitem = self._reqTypeByName(name)

        norm, info = await typeitem.norm(valu)
        return typeitem.tostorm(norm, virts=info.get('virts'))

    @stormfunc(readonly=True)
    async def trycast(self, name, valu):
        name = await toprim(name)
        valu = await tostor(valu)

        typeitem = self._reqTypeByName(name)

        try:
            norm, info = await typeitem.norm(valu)
            return True, typeitem.tostorm(norm, virts=info.get('virts'))

        except s_exc.BadTypeValu as exc:
            return False, s_common.excinfo(exc)

    @stormfunc(readonly=True)
    async def _repr(self, name, valu):
        name = await tostr(name)
        valu = await tostor(valu)

        parts = name.strip().split('.')
        name = parts[0]

        try:
            typeitem = self._reqTypeByName(name)
            if len(parts) > 1:
                typeitem = typeitem.getVirtType(parts[1])

            if isinstance(valu, (Valu, s_node.Node)):
                tval = valu.valu if isinstance(valu, Valu) else valu.ndef
                valu = tval if typeitem.ispoly else tval[1]

            return typeitem.repr(valu)
        except s_exc.SynErr:
            raise
        except Exception as e:
            raise s_exc.BadArg(mesg=f'Failed to repr {name=} valu={s_common.trimText(repr(valu))}; {e}') from None

    @stormfunc(readonly=True)
    async def _exit(self, mesg=None):
        if mesg:
            mesg = await self._get_mesg(mesg)
            await self.runt.warn(mesg, log=False)
            raise s_stormctrl.StormExit(mesg=mesg)
        raise s_stormctrl.StormExit()

    @stormfunc(readonly=True)
    async def _sorted(self, valu, reverse=False):

        if isinstance(valu, dict):
            items = list(valu.items())
        else:
            items = [item async for item in toiter(valu)]

        for item in sorted(items, reverse=reverse):
            yield item

    @stormfunc(readonly=True)
    async def _set(self, *vals):
        return Set(vals)

    @stormfunc(readonly=True)
    async def _guid(self, *args, valu=undef):
        if args:
            if valu is not undef:
                raise s_exc.BadArg(mesg='Valu cannot be specified if positional arguments are provided')
            args = await tostor(args, packsafe=True, nidnorm=True)
            return s_common.guid(args)

        if valu is not undef:
            valu = await tostor(valu, packsafe=True, nidnorm=True)
            return s_common.guid(valu)

        return s_common.guid()

    @stormfunc(readonly=True)
    async def _len(self, item):

        if isinstance(item, (types.GeneratorType, types.AsyncGeneratorType)):
            size = 0
            async for _ in s_coro.agen(item):
                size += 1
                await asyncio.sleep(0)
            return size

        try:
            return len(item)
        except TypeError:
            name = f'{item.__class__.__module__}.{item.__class__.__name__}'
            raise s_exc.StormRuntimeError(mesg=f'Object {name} does not have a length.', name=name) from None
        except Exception as e:  # pragma: no cover
            name = f'{item.__class__.__module__}.{item.__class__.__name__}'
            raise s_exc.StormRuntimeError(mesg=f'Unknown error during len(): {repr(e)}', name=name)

    @stormfunc(readonly=True)
    async def _min(self, *args):
        args = await toprim(args)
        # allow passing in a list of ints
        vals = []
        for arg in args:
            if isinstance(arg, (list, tuple)):
                vals.extend(arg)
                continue
            vals.append(arg)

        if len(vals) < 1:
            mesg = '$lib.min() must have at least one argument or a list containing at least one value.'
            raise s_exc.BadArg(mesg=mesg)

        ints = [await toint(x) for x in vals]
        return min(ints)

    @stormfunc(readonly=True)
    async def _max(self, *args):
        args = await toprim(args)
        # allow passing in a list of ints
        vals = []
        for arg in args:
            if isinstance(arg, (list, tuple)):
                vals.extend(arg)
                continue
            vals.append(arg)

        if len(vals) < 1:
            mesg = '$lib.max() must have at least one argument or a list containing at least one value.'
            raise s_exc.BadArg(mesg=mesg)

        ints = [await toint(x) for x in vals]
        return max(ints)

    @staticmethod
    async def _get_mesg(mesg):
        if not isinstance(mesg, str):
            mesg = await torepr(mesg)
        return mesg

    @stormfunc(readonly=True)
    async def _print(self, mesg):
        mesg = await self._get_mesg(mesg)
        await self.runt.printf(mesg)

    @stormfunc(readonly=True)
    async def _raise(self, name, mesg, **info):
        name = await tostr(name)
        mesg = await tostr(mesg)
        info = await toprim(info)
        s_json.reqjsonsafe(info)

        ctor = s_exc.getSynErrCtor(name, None)
        if ctor is not None:
            raise ctor(mesg=mesg, **info)

        info['mesg'] = mesg
        info['errname'] = name
        raise s_exc.StormRaise(**info)

    @stormfunc(readonly=True)
    async def _range(self, stop, start=None, step=None):
        stop = await toint(stop)
        start = await toint(start, True)
        step = await toint(step, True)

        if start is not None:
            if step is not None:
                genr = range(start, stop, step)
            else:
                genr = range(start, stop)
        else:
            genr = range(stop)

        for valu in genr:
            yield valu
            await asyncio.sleep(0)

    @stormfunc(readonly=True)
    async def _pprint(self, item, prefix='', clamp=None):
        if clamp is not None:
            clamp = await toint(clamp)

            if clamp < 3:
                mesg = 'Invalid clamp length.'
                raise s_exc.BadArg(mesg=mesg, clamp=clamp)

        try:
            item = await toprim(item)
        except s_exc.NoSuchType:
            pass

        lines = pprint.pformat(item).splitlines()

        for line in lines:
            fline = f'{prefix}{line}'
            if clamp and len(fline) > clamp:
                await self.runt.printf(f'{fline[:clamp - 3]}...')
            else:
                await self.runt.printf(fline)

    @stormfunc(readonly=True)
    async def _warn(self, mesg):
        mesg = await self._get_mesg(mesg)
        await self.runt.warn(mesg, log=False)

    @stormfunc(readonly=True)
    async def _fire(self, name, **info):
        info = await toprim(info)
        s_json.reqjsonsafe(info)
        await self.runt.bus.fire('storm:fire', type=name, data=info)

    def _ctorGlobalVars(self, path=None):
        return GlobalVars(path=path)

    def _ctorEnvVars(self, path=None):
        return EnvVars(path=path)

    def _ctorRuntVars(self, path=None):
        return RuntVars(path=path)

@registry.registerLib
class LibDict(Lib):
    '''
    A Storm Library for interacting with dictionaries.
    '''
    _storm_locals = (
        {'name': 'has', 'desc': 'Check a dictionary has a specific key.',
         'type': {'type': 'function', '_funcname': '_has',
                  'args': (
                      {'name': 'valu', 'type': 'dict', 'desc': 'The dictionary being checked.'},
                      {'name': 'key', 'type': 'any', 'desc': 'The key to check.'},
                  ),
                  'returns': {'type': 'boolean', 'desc': 'True if the key is present, false if the key is not present.'}}},
        {'name': 'keys', 'desc': 'Retrieve a list of keys in the specified dictionary.',
         'type': {'type': 'function', '_funcname': '_keys',
                  'args': (
                      {'name': 'valu', 'type': 'dict', 'desc': 'The dictionary to operate on.'},
                  ),
                  'returns': {'type': 'list', 'desc': 'List of keys in the specified dictionary.', }}},
        {'name': 'fromlist', 'desc': 'Construct a dictionary from a list of key/value tuples.',
         'type': {'type': 'function', '_funcname': '_fromlist',
                  'args': (
                      {'name': 'valu', 'type': 'list', 'desc': 'The list of key/value tuples.'},
                  ),
                  'returns': {'type': 'dict', 'desc': 'The new dictionary.', }}},
        {'name': 'pop', 'desc': 'Remove specified key and return the corresponding value.',
         'type': {'type': 'function', '_funcname': '_pop',
                  'args': (
                      {'name': 'valu', 'type': 'dict', 'desc': 'The dictionary to operate on.'},
                      {'name': 'key', 'type': 'any', 'desc': 'The key to pop.'},
                      {'name': 'default', 'type': 'any', 'default': '$lib.undef',
                       'desc': 'Optional default value to return if the key does not exist in the dictionary.'},
                  ),
                  'returns': {'type': 'any', 'desc': 'The popped value.', }}},
        {'name': 'update', 'desc': 'Update the specified dictionary with keys/values from another dictionary.',
         'type': {'type': 'function', '_funcname': '_update',
                  'args': (
                      {'name': 'valu', 'type': 'dict', 'desc': 'The target dictionary (update to).'},
                      {'name': 'other', 'type': 'dict', 'desc': 'The source dictionary (update from).'},
                  ),
                  'returns': {'type': 'null'}}},
        {'name': 'values', 'desc': 'Retrieve a list of values in the specified dictionary.',
         'type': {'type': 'function', '_funcname': '_values',
                  'args': (
                      {'name': 'valu', 'type': 'dict', 'desc': 'The dictionary to operate on.'},
                  ),
                  'returns': {'type': 'list', 'desc': 'List of values in the specified dictionary.', }}},
    )
    _storm_lib_path = ('dict',)

    def getObjLocals(self):
        return {
            'has': self._has,
            'keys': self._keys,
            'fromlist': self._fromlist,
            'pop': self._pop,
            'update': self._update,
            'values': self._values,
        }

    async def _check_type(self, valu, name='valu'):
        if isinstance(valu, (dict, Dict)):
            return

        typ = getattr(valu, '_storm_typename', None)
        if typ is None:
            prim = await toprim(valu)
            typ = type(prim).__name__

        mesg = f'{name} argument must be a dict, not {typ}.'
        raise s_exc.BadArg(mesg=mesg)

    @stormfunc(readonly=True)
    async def _has(self, valu, key):
        await self._check_type(valu)

        key = await toprim(key)
        if isinstance(valu, dict):
            return key in valu

        return await valu._storm_contains(key)

    @stormfunc(readonly=True)
    async def _keys(self, valu):
        await self._check_type(valu)

        if isinstance(valu, dict):
            return list(valu.keys())

        return await valu._storm_keys()

    @stormfunc(readonly=True)
    async def _fromlist(self, valu):
        valu = await toprim(valu)
        if not isinstance(valu, (list, tuple)):
            mesg = '$lib.dict.fromlist() argument must be an array.'
            raise s_exc.BadArg(mesg=mesg)

        for item in valu:
            if not isinstance(item, (list, tuple)):
                mesg = '$lib.dict.fromlist() array elements must be an array.'
                raise s_exc.BadArg(mesg=mesg)

            if len(item) != 2:
                mesg = '$lib.dict.fromlist() argument must be an array of (key, value) pairs.'
                raise s_exc.BadArg(mesg=mesg)

            if not isinstance(item[0], (str, int)):
                mesg = '$lib.dict.fromlist() keys must be str or int types.'
                raise s_exc.BadArg(mesg=mesg)

        return s_msgpack.deepcopy(dict(valu), use_list=True)

    @stormfunc(readonly=True)
    async def _pop(self, valu, key, default=undef):
        await self._check_type(valu)

        key = await toprim(key)

        if isinstance(valu, dict):
            if key not in valu:
                if default is undef:
                    mesg = f'Key {key} does not exist in dictionary.'
                    raise s_exc.BadArg(mesg=mesg)
                return await toprim(default)
            return valu.pop(key)

        return await valu._storm_pop(key, default)

    @stormfunc(readonly=True)
    async def _update(self, valu, other):
        await self._check_type(valu)
        await self._check_type(other, name='other')

        if isinstance(valu, dict):
            if isinstance(other, dict):
                valu.update(other)
                return

            async for k, v in other.iter():
                valu[k] = v
            return

        await valu._storm_update(other)

    @stormfunc(readonly=True)
    async def _values(self, valu):
        await self._check_type(valu)

        if isinstance(valu, dict):
            return list(valu.values())

        return await valu._storm_values()

@registry.registerLib
class LibAxon(Lib):
    '''
    A Storm library for interacting with the Cortex's Axon.

    For APIs that accept an ssl argument, the dictionary may contain the following values::

        ({
            'verify': <bool> - Perform SSL/TLS verification. Default is True.
            'client_cert': <str> - PEM encoded full chain certificate for use in mTLS.
            'client_key': <str> - PEM encoded key for use in mTLS. Alternatively, can be included in client_cert.
        })

    For APIs that accept a proxy argument, the following values are supported::

        `(true)`: Use the proxy defined by the http:proxy configuration option if set.
        `(false)`: Do not use the proxy defined by the http:proxy configuration option if set.
        <str>: A proxy URL string.

    Notes:
        When no User-Agent header is specified, the request sent to the Axon carries the
        Cortex's own default User-Agent, so a Storm-initiated fetch has one consistent origin
        identity regardless of which service actually sends the request. A User-Agent header
        provided in the headers argument always overrides the default, regardless of casing,
        and persists across the request to the Axon.
    '''
    _storm_locals = (
        {'name': 'wget', 'desc': """
            A method to download an HTTP(S) resource into the Cortex's Axon.

            Notes:
                The response body will be stored regardless of the status code. See the `Axon.wget()` API
                documentation to see the complete structure of the response dictionary.

            Example:
                Get the Vertex Project website::

                    $headers = ({})
                    $headers."User-Agent" = Foo/Bar

                    $resp = $lib.axon.wget("http://vertex.link", method=GET, headers=$headers)
                    if $resp.ok { $lib.print(`Downloaded: {$resp.size} bytes`) }
            """,
         'type': {'type': 'function', '_funcname': 'wget',
                  'args': (
                      {'name': 'url', 'type': 'str', 'desc': 'The URL to download'},
                      {'name': 'headers', 'type': 'dict', 'desc': 'An optional dictionary of HTTP headers to send.',
                       'default': None},
                      {'name': 'params', 'type': 'dict', 'desc': 'An optional dictionary of URL parameters to add.',
                       'default': None},
                      {'name': 'method', 'type': 'str', 'desc': 'The HTTP method to use.', 'default': 'GET'},
                      {'name': 'json', 'type': 'dict', 'desc': 'A JSON object to send as the body.',
                       'default': None},
                      {'name': 'body', 'type': 'bytes', 'desc': 'Bytes to send as the body.',
                       'default': None},
                      {'name': 'ssl', 'type': 'dict',
                       'desc': 'Optional SSL/TLS options. See $lib.axon help for additional details.',
                       'default': None},
                      {'name': 'timeout', 'type': 'int', 'desc': 'Timeout for the download operation.',
                       'default': None},
                      {'name': 'proxy', 'type': ['boolean', 'str'],
                       'desc': 'Configure proxy usage. See $lib.axon help for additional details.',
                       'default': True},
                  ),
                  'returns': {'type': 'dict', 'desc': 'A status dictionary of metadata.'}}},
        {'name': 'wput', 'desc': """
            A method to upload a blob from the axon to an HTTP(S) endpoint.
            """,
         'type': {'type': 'function', '_funcname': 'wput',
                  'args': (
                      {'name': 'sha256', 'type': 'str', 'desc': 'The sha256 of the file blob to upload.'},
                      {'name': 'url', 'type': 'str', 'desc': 'The URL to upload the file to.'},
                      {'name': 'headers', 'type': 'dict', 'desc': 'An optional dictionary of HTTP headers to send.',
                       'default': None},
                      {'name': 'params', 'type': 'dict', 'desc': 'An optional dictionary of URL parameters to add.',
                       'default': None},
                      {'name': 'method', 'type': 'str', 'desc': 'The HTTP method to use.',
                       'default': 'PUT'},
                      {'name': 'ssl', 'type': 'dict',
                       'desc': 'Optional SSL/TLS options. See $lib.axon help for additional details.',
                       'default': None},
                      {'name': 'timeout', 'type': 'int', 'desc': 'Timeout for the download operation.',
                       'default': None},
                      {'name': 'proxy', 'type': ['boolean', 'str'],
                       'desc': 'Configure proxy usage. See $lib.axon help for additional details.',
                       'default': True},
                  ),
                  'returns': {'type': 'dict', 'desc': 'A status dictionary of metadata.'}}},
        {'name': 'urlfile', 'desc': '''
            Retrieve the target URL using the wget() function and construct an inet:urlfile node from the response.

            Notes:
                This accepts the same arguments as `$lib.axon.wget()`.
                ''',
         'type': {'type': 'function', '_funcname': 'urlfile',
                  'args': (
                      {'name': '*args', 'type': 'any', 'desc': 'Args from `$lib.axon.wget()`.'},
                      {'name': '**kwargs', 'type': 'any', 'desc': 'Args from `$lib.axon.wget()`.'},
                  ),
                  'returns': {'type': ['node', 'null'],
                              'desc': 'The `inet:urlfile` node on success,  `null` on error.'}}},
        {'name': 'del', 'desc': '''
            Remove the bytes from the Cortex's Axon by sha256.

            Example:
                Delete files from the axon based on a tag::

                    file:bytes#foo +:sha256 $lib.axon.del(:sha256)
        ''',
         'type': {'type': 'function', '_funcname': 'del_',
                  'args': (
                      {'name': 'sha256', 'type': 'str',
                       'desc': 'The sha256 of the bytes to remove from the Axon.'},
                  ),
                  'returns': {'type': 'boolean', 'desc': 'True if the bytes were found and removed.'}}},

        {'name': 'dels', 'desc': '''
            Remove multiple byte blobs from the Cortex's Axon by a list of sha256 hashes.

            Example:
                Delete a list of files (by hash) from the Axon::

                    $list = ($hash0, $hash1, $hash2)
                    $lib.axon.dels($list)
        ''',
         'type': {'type': 'function', '_funcname': 'dels',
                  'args': (
                      {'name': 'sha256s', 'type': 'list', 'desc': 'A list of sha256 hashes to remove from the Axon.'},
                  ),
                  'returns': {'type': 'list',
                              'desc': 'A list of boolean values that are True if the bytes were found.'}}},

        {'name': 'list', 'desc': '''
        List (offset, sha256, size) tuples for files in the Axon in added order.

        Example:
            List files::

                for ($offs, $sha256, $size) in $lib.axon.list() {
                    $lib.print($sha256)
                }

            Start list from offset 10::

                for ($offs, $sha256, $size) in $lib.axon.list(10) {
                    $lib.print($sha256)
                }
        ''',
         'type': {'type': 'function', '_funcname': 'list',
                  'args': (
                      {'name': 'offs', 'type': 'int', 'desc': 'The offset to start from.', 'default': 0},
                      {'name': 'wait', 'type': 'boolean', 'default': False,
                        'desc': 'Wait for new results and yield them in realtime.'},
                      {'name': 'timeout', 'type': 'int', 'default': None,
                        'desc': 'The maximum time to wait for a new result before returning.'},
                  ),
                  'returns': {'name': 'yields', 'type': 'list',
                              'desc': 'Tuple of (offset, sha256, size) in added order.'}}},
        {'name': 'readlines', 'desc': '''
        Yields lines of text from a plain-text file stored in the Axon.

        Examples::

            // Get the lines for a given file.
            for $line in $lib.axon.readlines($sha256) {
                $dostuff($line)
            }
        ''',
         'type': {'type': 'function', '_funcname': 'readlines',
                  'args': (
                      {'name': 'sha256', 'type': 'str', 'desc': 'The SHA256 hash of the file.'},
                      {'name': 'errors', 'type': 'str', 'default': 'ignore',
                       'desc': 'Specify how encoding errors should handled.'},
                  ),
                  'returns': {'name': 'yields', 'type': 'str',
                              'desc': 'A line of text from the file.'}}},

        {'name': 'jsonlines', 'desc': '''
        Yields JSON objects from a JSON-lines file stored in the Axon.

        Example:
            Get the JSON objects from a given JSONL file::

                for $item in $lib.axon.jsonlines($sha256) {
                    $dostuff($item)
                }
        ''',
         'type': {'type': 'function', '_funcname': 'jsonlines',
                  'args': (
                      {'name': 'sha256', 'type': 'str', 'desc': 'The SHA256 hash of the file.'},
                      {'name': 'errors', 'type': 'str', 'default': 'ignore',
                       'desc': 'Specify how encoding errors should handled.'},
                  ),
                  'returns': {'name': 'yields', 'type': 'any',
                              'desc': 'A JSON object parsed from a line of text.'}}},
        {'name': 'csvrows', 'desc': '''
            Yields CSV rows from a CSV file stored in the Axon.

            Notes:
                The dialect and fmtparams expose the Python csv.reader() parameters.

            Example:
                Get the rows from a given csv file::

                    for $row in $lib.axon.csvrows($sha256) {
                        $dostuff($row)
                    }

                Get the rows from a given tab separated file::

                    for $row in $lib.axon.csvrows($sha256, delimiter="\\t") {
                        $dostuff($row)
                    }
            ''',
         'type': {'type': 'function', '_funcname': 'csvrows',
                  'args': (
                      {'name': 'sha256', 'type': 'str', 'desc': 'The SHA256 hash of the file.'},
                      {'name': 'dialect', 'type': 'str', 'desc': 'The default CSV dialect to use.',
                       'default': 'excel'},
                      {'name': 'errors', 'type': 'str', 'default': 'ignore',
                       'desc': 'Specify how encoding errors should handled.'},
                      {'name': '**fmtparams', 'type': 'any', 'desc': 'Format arguments.'},
                  ),
                  'returns': {'name': 'yields', 'type': 'list',
                              'desc': 'A list of strings from the CSV file.'}}},
        {'name': 'metrics', 'desc': '''
        Get runtime metrics of the Axon.

        Example:
            Print the total number of files stored in the Axon::

                $data = $lib.axon.metrics()
                $lib.print(`The Axon has {$data."file:count"} files`)
        ''',
        'type': {'type': 'function', '_funcname': 'metrics',
                 'returns': {'type': 'dict', 'desc': 'A dictionary containing runtime data about the Axon.'}}},
        {'name': 'put', 'desc': '''
            Save the given bytes variable to the Axon the Cortex is configured to use.

            Examples:
                Save a base64 encoded buffer to the Axon::

                    storm> $s='dGVzdA==' $buf=$lib.base64.decode($s) ($size, $sha256)=$lib.axon.put($buf)
                         $lib.print(`size={$size} sha256={$sha256}`)

                    size=4 sha256=9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08''',
         'type': {'type': 'function', '_funcname': 'put',
                  'args': (
                      {'name': 'byts', 'type': 'bytes', 'desc': 'The bytes to save.', },
                  ),
                  'returns': {'type': 'list', 'desc': 'A tuple of the file size and sha256 value.', }}},
        {'name': 'has', 'desc': '''
            Check if the Axon the Cortex is configured to use has a given sha256 value.

            Examples:
                Check if the Axon has a given file::

                    // This example assumes the Axon does have the bytes
                    storm> if $lib.axon.has(9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08) {
                            $lib.print("Has bytes")
                        } else {
                            $lib.print("Does not have bytes")
                        }
            ''',
         'type': {'type': 'function', '_funcname': 'has',
                  'args': (
                      {'name': 'sha256', 'type': 'str', 'desc': 'The sha256 value to check.', },
                  ),
                  'returns': {'type': 'boolean', 'desc': 'True if the Axon has the file, false if it does not.', }}},
        {'name': 'size', 'desc': '''
            Return the size of the bytes stored in the Axon for the given sha256.

            Examples:
                Get the size for a file given a variable named `$sha256`::

                    $size = $lib.axon.size($sha256)
            ''',
         'type': {'type': 'function', '_funcname': 'size',
                  'args': (
                      {'name': 'sha256', 'type': 'str', 'desc': 'The sha256 value to check.', },
                  ),
                  'returns': {'type': ['int', 'null'],
                              'desc': 'The size of the file or `null` if the file is not found.', }}},
        {'name': 'hashset', 'desc': '''
            Return additional hashes of the bytes stored in the Axon for the given sha256.

            Examples:
                Get the md5 hash for a file given a variable named `$sha256`::

                    $hashset = $lib.axon.hashset($sha256)
                    $md5 = $hashset.md5
            ''',
         'type': {'type': 'function', '_funcname': 'hashset',
                  'args': (
                      {'name': 'sha256', 'type': 'str', 'desc': 'The sha256 value to calculate hashes for.', },
                  ),
                  'returns': {'type': 'dict', 'desc': 'A dictionary of additional hashes.', }}},

        {'name': 'read', 'desc': '''
            Read bytes from a file stored in the Axon by its SHA256 hash.

            Examples:
                Read 100 bytes starting at offset 0::

                    $byts = $lib.axon.read($sha256, size=100)

                Read 50 bytes starting at offset 200::

                    $byts = $lib.axon.read($sha256, offs=200, size=50)
            ''',
         'type': {'type': 'function', '_funcname': 'read',
                  'args': (
                      {'name': 'sha256', 'type': 'str', 'desc': 'The SHA256 hash of the file to read.'},
                      {'name': 'offs', 'type': 'int', 'default': 0,
                       'desc': 'The offset to start reading from.'},
                      {'name': 'size', 'type': 'int', 'default': s_const.mebibyte,
                       'desc': 'The number of bytes to read. Max is 1 MiB.'},
                  ),
                  'returns': {'type': 'bytes', 'desc': 'The requested bytes from the file.'}}},

        {'name': 'unpack', 'desc': '''
            Unpack bytes from a file stored in the Axon into a struct using the specified format.

            Examples:
                Unpack two 32-bit integers from the start of a file::

                    $nums = $lib.axon.unpack($sha256, '<II')

                Unpack a 64-bit float starting at offset 100::

                    $float = $lib.axon.unpack($sha256, '<d', offs=100)
            ''',
         'type': {'type': 'function', '_funcname': 'unpack',
                  'args': (
                      {'name': 'sha256', 'type': 'str', 'desc': 'The SHA256 hash of the file to read.'},
                      {'name': 'fmt', 'type': 'str', 'desc': 'The struct format string.'},
                      {'name': 'offs', 'type': 'int', 'default': 0,
                       'desc': 'The offset to start reading from.'},
                  ),
                  'returns': {'type': 'list', 'desc': 'The unpacked values as a tuple.'}}},

        {'name': 'upload', 'desc': '''
            Upload a stream of bytes to the Axon as a file.

            Examples:
                Upload bytes from a generator::

                    function getBytesChunks() {
                        emit $lib.base64.decode(Zm9vYmFy)
                    }

                    ($size, $sha256) = $lib.axon.upload($getBytesChunks())
            ''',
         'type': {'type': 'function', '_funcname': 'upload',
                  'args': (
                      {'name': 'genr', 'type': 'generator', 'desc': 'A generator which yields bytes.', },
                  ),
                  'returns': {'type': 'list', 'desc': 'A tuple of the file size and sha256 value.', }}},
    )
    _storm_lib_path = ('axon',)

    def getObjLocals(self):
        return {
            'wget': self.wget,
            'wput': self.wput,
            'urlfile': self.urlfile,
            'del': self.del_,
            'dels': self.dels,
            'list': self.list,
            'readlines': self.readlines,
            'jsonlines': self.jsonlines,
            'csvrows': self.csvrows,
            'metrics': self.metrics,
            'put': self.put,
            'has': self.has,
            'size': self.size,
            'upload': self.upload,
            'hashset': self.hashset,
            'read': self.read,
            'unpack': self.unpack,
        }

    @stormfunc(readonly=True)
    async def readlines(self, sha256, errors='ignore'):
        self.runt.confirm(('axon', 'get'))
        axon = await self.runt.view.core.getAxon()

        sha256 = await tostr(sha256)
        async for line in axon.readlines(sha256, errors=errors):
            yield line

    @stormfunc(readonly=True)
    async def jsonlines(self, sha256, errors='ignore'):
        self.runt.confirm(('axon', 'get'))
        axon = await self.runt.view.core.getAxon()

        sha256 = await tostr(sha256)
        async for line in axon.jsonlines(sha256):
            yield line

    async def dels(self, sha256s):

        self.runt.confirm(('axon', 'del'))

        sha256s = await toprim(sha256s)

        if not isinstance(sha256s, (list, tuple)):
            raise s_exc.BadArg()

        hashes = [s_common.uhex(s) for s in sha256s]

        axon = await self.runt.view.core.getAxon()
        return await axon.dels(hashes)

    async def del_(self, sha256):

        self.runt.confirm(('axon', 'del'))

        sha256 = await tostr(sha256)

        sha256b = s_common.uhex(sha256)
        axon = await self.runt.view.core.getAxon()
        return await axon.del_(sha256b)

    async def wget(self, url, headers=None, params=None, method='GET', json=None, body=None,
                   ssl=None, timeout=None, proxy=True):

        self.runt.confirm(('axon', 'upload'))

        url = await tostr(url)
        method = await tostr(method)

        ssl = await toprim(ssl)
        body = await toprim(body)
        json = await toprim(json)
        params = await toprim(params)
        headers = await toprim(headers)
        timeout = await toprim(timeout)
        proxy = await toprim(proxy)

        params = strifyHttpArg(params, multi=True)
        headers = strifyHttpArg(headers)

        # a Storm-supplied User-Agent must persist to the Axon; when absent, the Cortex's
        # own default is used so the request has one consistent origin identity regardless
        # of which cell actually sends the request
        headers = s_httpclient.setDefaultUserAgent(headers, self.runt.view.core.getUserAgent())

        kwargs = {
            'proxy': await resolveAxonProxyArg(proxy)
        }

        axon = await self.runt.view.core.getAxon()
        resp = await axon.wget(url, headers=headers, params=params, method=method, json=json, body=body,
                               ssl=ssl, timeout=timeout, **kwargs)
        resp['original_url'] = url
        return resp

    async def wput(self, sha256, url, headers=None, params=None, method='PUT',
                   ssl=None, timeout=None, proxy=True):

        # reading the blob and sending it out are separate capabilities; the Axon
        # requires axon.wput of its own callers, and $lib.inet.http.request confirms
        # both for the equivalent sha256 field path
        self.runt.confirm(('axon', 'get'))
        self.runt.confirm(('axon', 'wput'))

        url = await tostr(url)
        ssl = await toprim(ssl)
        sha256 = await tostr(sha256)
        method = await tostr(method)
        proxy = await toprim(proxy)

        params = await toprim(params)
        headers = await toprim(headers)
        timeout = await toprim(timeout)

        params = strifyHttpArg(params, multi=True)
        headers = strifyHttpArg(headers)

        # a Storm-supplied User-Agent must persist to the Axon; when absent, the Cortex's
        # own default is used so the request has one consistent origin identity regardless
        # of which cell actually sends the request
        headers = s_httpclient.setDefaultUserAgent(headers, self.runt.view.core.getUserAgent())

        kwargs = {
            'proxy': await resolveAxonProxyArg(proxy)
        }

        axon = await self.runt.view.core.getAxon()
        sha256byts = s_common.uhex(sha256)

        return await axon.wput(sha256byts, url, headers=headers, params=params, method=method,
                               ssl=ssl, timeout=timeout, **kwargs)

    async def urlfile(self, *args, **kwargs):
        gateiden = self.runt.view.wlyr.iden
        self.runt.confirm(('node', 'add', 'file:bytes'), gateiden=gateiden)
        self.runt.confirm(('node', 'add', 'inet:urlfile'), gateiden=gateiden)

        resp = await self.wget(*args, **kwargs)
        code = resp.get('code')

        if code != 200:
            mesg = f'$lib.axon.urlfile(): HTTP code {code}: {resp.get("reason")}'
            await self.runt.warn(mesg, log=False)
            return

        now = (await self.runt.model.type('time').norm('now'))[0]

        original_url = resp.get('original_url')
        hashes = resp.get('hashes')
        sha256 = hashes.get('sha256')
        props = {
            'size': resp.get('size'),
            'md5': hashes.get('md5'),
            'sha1': hashes.get('sha1'),
            'sha256': sha256,
        }

        valu = {'sha256': sha256}
        filenode = await self.runt.view.addNode('file:bytes', valu, props=props)

        if not filenode.get('name'):
            info = s_urlhelp.chopurl(original_url)
            base = info.get('path').strip('/').split('/')[-1]
            if base:
                await filenode.set('name', base)

        # props = {'seen': now}
        props = {}
        fileref = NodeRef((filenode.ndef, None))
        urlfile = await self.runt.view.addNode('inet:urlfile', (original_url, fileref), props=props)

        history = resp.get('history')
        if history is not None:
            redirs = []
            src = original_url

            # We skip the first entry in history, since that URL is the original URL
            # having been redirected. The second+ history item represents the
            # requested URL. We then capture the last part of the chain in our list.
            # The recorded URLs after the original_url are all the resolved URLS,
            # since Location headers may be partial paths and this avoids needing to
            # do url introspection that has already been done by the Axon.

            for info in history[1:]:
                url = info.get('url')
                redirs.append((src, url))
                src = url

            redirs.append((src, resp.get('url')))

            for valu in redirs:
                # props = {'seen': now}
                props = {}
                await self.runt.view.addNode('inet:url:redir', valu, props=props)

        return urlfile

    @stormfunc(readonly=True)
    async def list(self, offs=0, wait=False, timeout=None):
        offs = await toint(offs)
        wait = await tobool(wait)
        timeout = await toint(timeout, noneok=True)

        self.runt.confirm(('axon', 'has'))

        axon = await self.runt.view.core.getAxon()

        async for item in axon.hashes(offs, wait=wait, timeout=timeout):
            yield (item[0], s_common.ehex(item[1][0]), item[1][1])

    @stormfunc(readonly=True)
    async def csvrows(self, sha256, dialect='excel', errors='ignore', **fmtparams):

        self.runt.confirm(('axon', 'get'))

        axon = await self.runt.view.core.getAxon()

        sha256 = await tostr(sha256)
        dialect = await tostr(dialect)
        fmtparams = await toprim(fmtparams)
        async for item in axon.csvrows(s_common.uhex(sha256), dialect=dialect,
                                       errors=errors, **fmtparams):
            yield item
            await asyncio.sleep(0)

    @stormfunc(readonly=True)
    async def metrics(self):
        self.runt.confirm(('axon', 'has'))
        axon = await self.runt.view.core.getAxon()
        return await axon.metrics()

    async def upload(self, genr):

        self.runt.confirm(('axon', 'upload'))

        axon = await self.runt.view.core.getAxon()
        async with await axon.upload() as upload:
            async for byts in s_coro.agen(genr):
                await upload.write(byts)
            size, sha256 = await upload.save()
            return size, s_common.ehex(sha256)

    @stormfunc(readonly=True)
    async def has(self, sha256):
        sha256 = await tostr(sha256, noneok=True)
        if sha256 is None:
            return None

        self.runt.confirm(('axon', 'has'))

        axon = await self.runt.view.core.getAxon()
        return await axon.has(s_common.uhex(sha256))

    @stormfunc(readonly=True)
    async def size(self, sha256):
        sha256 = await tostr(sha256)

        self.runt.confirm(('axon', 'has'))

        axon = await self.runt.view.core.getAxon()
        return await axon.size(s_common.uhex(sha256))

    async def put(self, byts):
        if not isinstance(byts, bytes):
            mesg = '$lib.axon.put() requires a bytes argument'
            raise s_exc.BadArg(mesg=mesg)

        self.runt.confirm(('axon', 'upload'))

        sha256 = hashlib.sha256(byts).digest()

        axon = await self.runt.view.core.getAxon()
        if await axon.has(sha256):
            return (len(byts), s_common.ehex(sha256))

        size, sha256 = await axon.put(byts)
        return (size, s_common.ehex(sha256))

    @stormfunc(readonly=True)
    async def hashset(self, sha256):
        sha256 = await tostr(sha256)

        self.runt.confirm(('axon', 'has'))

        axon = await self.runt.view.core.getAxon()
        return await axon.hashset(s_common.uhex(sha256))

    @stormfunc(readonly=True)
    async def read(self, sha256, offs=0, size=s_const.mebibyte):
        '''
        Read bytes from a file in the Axon.
        '''
        sha256 = await tostr(sha256)
        size = await toint(size)
        offs = await toint(offs)

        if size > s_const.mebibyte:
            mesg = f'Size must be between 1 and {s_const.mebibyte} bytes'
            raise s_exc.BadArg(mesg=mesg)

        self.runt.confirm(('axon', 'get'))

        axon = await self.runt.view.core.getAxon()

        byts = b''
        async for chunk in axon.get(s_common.uhex(sha256), offs=offs, size=size):
            byts += chunk
        return byts

    @stormfunc(readonly=True)
    async def unpack(self, sha256, fmt, offs=0):
        '''
        Unpack bytes from a file in the Axon using struct.
        '''
        sha256 = await tostr(sha256)
        fmt = await tostr(fmt)
        offs = await toint(offs)

        self.runt.confirm(('axon', 'get'))

        axon = await self.runt.view.core.getAxon()
        return await axon.unpack(s_common.uhex(sha256), fmt, offs=offs)

@registry.registerLib
class LibLift(Lib):
    '''
    A Storm Library for interacting with lift helpers.
    '''
    _storm_locals = (
        {'name': 'byPropAlts', 'desc': 'Lift nodes by a property value, including alternate property values.',
         'type': {'type': 'function', '_funcname': '_byPropAlts',
                  'args': (
                      {'name': 'name', 'desc': 'The name of the property to lift by.', 'type': 'str'},
                      {'name': 'valu', 'type': 'prim', 'desc': 'The value for the property.'},
                      {'name': 'cmpr', 'type': 'str', 'desc': 'The comparison operation to use on the value.', 'default': '='},
                  ),
                  'returns': {'name': 'Yields', 'type': 'node', 'desc': 'Yields nodes.'}}},

        {'name': 'byNodeData', 'desc': 'Lift nodes which have a given nodedata name set on them.',
         'type': {'type': 'function', '_funcname': '_byNodeData',
                  'args': (
                      {'name': 'name', 'desc': 'The name of the nodedata key to lift by.', 'type': 'str', },
                  ),
                  'returns': {'name': 'Yields', 'type': 'node',
                              'desc': 'Yields nodes with the given nodedata name.'}}},

        {'name': 'byPropRefs', 'desc': 'Lift nodes which are referenced by properties of other nodes.',
         'type': {'type': 'function', '_funcname': '_byPropRefs',
                  'args': (
                      {'name': 'props', 'desc': 'The name of the props to check for references.', 'type': ['str', 'list']},
                      {'name': 'valu', 'type': 'prim', 'desc': 'The value for the property.', 'default': None},
                      {'name': 'cmpr', 'type': 'str', 'desc': 'The comparison operation to use on the value.', 'default': '='},
                  ),
                  'returns': {'name': 'Yields', 'type': 'node', 'desc': 'Yields nodes.'}}},

        {'name': 'byTypeValue', 'desc': 'Lift nodes which have a property with a specific type and value.',
         'type': {'type': 'function', '_funcname': '_byTypeValue',
                  'args': (
                      {'name': 'name', 'desc': 'The name of the type to lift.', 'type': 'str'},
                      {'name': 'valu', 'type': 'prim', 'desc': 'The value for the type.'},
                      {'name': 'cmpr', 'type': 'str', 'desc': 'The comparison operation to use on the value.', 'default': '='},
                  ),
                  'returns': {'name': 'Yields', 'type': 'node', 'desc': 'Yields nodes.'}}},

        {'name': 'byPropsDict', 'desc': 'Lift all nodes of a form which have a set of properties with specific values.',
         'type': {'type': 'function', '_funcname': '_byPropsDict',
                  'args': (
                      {'name': 'form', 'desc': 'The name of the form to lift.', 'type': 'str'},
                      {'name': 'props', 'desc': 'A dictionary of properties and values.', 'type': 'dict'},
                      {'name': 'errok', 'desc': 'If set, norming failures will not raise an exception.',
                       'type': 'boolean', 'default': False},
                  ),
                  'returns': {'name': 'Yields', 'type': 'node', 'desc': 'Yields nodes.'}}},

        {'name': 'tagsByPref',
         'desc': '''
            Lift syn:tag nodes by prefix.

            Notes:
                By default this will only return tags at the depth specified in the prefix.
                The depth argument may be provided to indicate the number of additional levels
                in the tag hierarchy to include.
            ''',
         'type': {'type': 'function', '_funcname': '_tagsByPref',
                  'args': (
                      {'name': 'prefix', 'type': 'str', 'desc': 'The prefix to search for.'},
                      {'name': 'depth', 'type': 'int', 'default': 0,
                       'desc': 'The number of additional levels in the tag hierarchy to include.'},
                  ),
                  'returns': {'name': 'Yields', 'type': 'node',
                              'desc': 'Yields syn:tag nodes with the given prefix.'}}},
    )
    _storm_lib_path = ('lift',)

    def getObjLocals(self):
        return {
            'byNodeData': self._byNodeData,
            'byPropAlts': self._byPropAlts,
            'byPropRefs': self._byPropRefs,
            'byPropsDict': self._byPropsDict,
            'byTypeValue': self._byTypeValue,
            'tagsByPref': self._tagsByPref,
        }

    @stormfunc(readonly=True)
    async def _byNodeData(self, name):
        name = await tostr(name)
        async for node in self.runt.view.nodesByDataName(name):
            yield node

    @stormfunc(readonly=True)
    async def _byPropAlts(self, name, valu, cmpr='='):

        name = await tostr(name)
        valu = await tostor(valu)
        cmpr = await tostr(cmpr)

        props = self.runt.model.reqPropList(name)
        if props[0].isform:
            mesg = '$lib.lift.byPropAlts cannot be used to lift by form value.'
            raise s_exc.BadArg(mesg=mesg, prop=name)

        for prop in props:
            async for node in self.runt.view.nodesByPropAlts(prop, cmpr, valu):
                yield node

    @stormfunc(readonly=True)
    async def _byPropRefs(self, props, valu=None, cmpr='='):

        props = await toprim(props)
        valu = await tostor(valu)
        cmpr = await tostr(cmpr)

        if not isinstance(props, tuple):
            props = (props,)

        flatprops = []
        for prop in props:
            plist = self.runt.model.reqPropList(prop)
            for item in plist:
                if not item.isform:
                    flatprops.extend(item.getAlts())
                else:
                    flatprops.append(item)

        def getType(prop):
            if prop.type.isarray:
                return prop.type.arraytype
            else:
                return prop.type

        genrs = []
        ptyp = getType(flatprops[0])
        form = ptyp.name

        if (ptyp.ispoly and not ptyp.hasforms) or (not ptyp.ispoly and self.runt.model.form(form) is None):
            mesg = '$lib.lift.byPropRefs props must be a type which is also a form.'
            raise s_exc.BadArg(mesg=mesg, type=form)

        for prop in flatprops:
            if getType(prop) != ptyp:
                mesg = '$lib.lift.byPropRefs props must all be of the same type.'
                raise s_exc.BadArg(mesg=mesg, props=props)

            genrs.append(self.runt.view.iterPropValuesWithCmpr(prop.full, cmpr, valu, array=prop.type.isarray))

        lastvalu = None

        async for indx, valu in s_common.merggenr2(genrs):
            if valu == lastvalu:
                continue

            lastvalu = valu

            if ptyp.ispoly:
                yield await self.runt.view.getNodeByNdef(valu)
            else:
                yield await self.runt.view.getNodeByNdef((form, valu))

    @stormfunc(readonly=True)
    async def _byPropsDict(self, form, props, errok=False):

        form = await tostr(form)
        props = await tostor(props)
        errok = await tobool(errok)

        form = self.runt.model.reqForm(form)
        norms = {}

        for propname, valu in list(props.items()):
            prop = form.reqProp(propname)

            try:
                norm, _ = await prop.type.norm(valu, opts=self.runt.view.normopts)
                norms[propname] = norm

            except s_exc.BadTypeValu as e:
                if not errok:
                    raise
                return

        for formname in self.runt.model.getChildForms(form.name):

            form = self.runt.model.form(formname)

            counts = []
            for propname, norm in norms.items():
                prop = form.reqProp(propname)
                count = await self.runt.view.getPropAltCount(prop, norm)
                counts.append((count, prop, norm))

            counts.sort(key=lambda x: x[0])

            count, prop, norm = counts[0]

            cmpr = '='
            if prop.type.ispoly:
                cmpr = 'ndef='

            async for node in self.runt.view.nodesByPropAlts(prop, cmpr, norm, norm=False):
                await asyncio.sleep(0)

                for count, prop, norm in counts[1:]:
                    if not node.hasPropAltsValu(prop, norm):
                        break
                else:
                    yield node

    @stormfunc(readonly=True)
    async def _byTypeValue(self, name, valu, cmpr='='):

        name = await tostr(name)
        valu = await tostor(valu)
        cmpr = await tostr(cmpr)

        if self.runt.model.prop(name) is not None:
            async for node in self.runt.view.nodesByPropValu(name, cmpr, valu):
                yield node

        async for node in self.runt.view.nodesByPropTypeValu(name, valu, cmpr=cmpr):
            yield node

    @stormfunc(readonly=True)
    async def _tagsByPref(self, prefix, depth=0):
        prefix = await tostr(prefix)
        depth = await toint(depth)

        view = self.runt.view
        async for name in view.getTagsByPref(prefix, depth=depth):
            if (node := await view.getNodeByNdef(('syn:tag', name))) is not None:
                yield node

@registry.registerLib
class LibTime(Lib):
    '''
    A Storm Library for interacting with timestamps.
    '''
    _storm_locals = (
        {'name': 'now', 'desc': 'Get the current epoch time in microseconds.',
         'type': {
             'type': 'function', '_funcname': '_now',
             'returns': {'desc': 'Epoch time in microseconds.', 'type': 'int', }}},
        {'name': 'fromunix',
         'desc': '''
            Normalize a timestamp from a unix epoch time in seconds to microseconds.

            Examples:
                Convert a timestamp from seconds to micros and format it::

                    storm> $seconds=1594684800 $micros=$lib.time.fromunix($seconds)
                         $str=$lib.time.format($micros, '%A %d, %B %Y') $lib.print($str)

                    Tuesday 14, July 2020''',
         'type': {'type': 'function', '_funcname': '_fromunix',
                  'args': (
                      {'name': 'secs', 'type': 'int', 'desc': 'Unix epoch time in seconds.', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The normalized time in microseconds.', }}},
        {'name': 'parse', 'desc': '''
            Parse a timestamp string using `datetime.strptime()` into an epoch timestamp.

            Examples:
                Parse a string as for its month/day/year value into a timestamp::

                    storm> $s='06/01/2020' $ts=$lib.time.parse($s, '%m/%d/%Y') $lib.print($ts)

                    1590969600000000''',
         'type': {'type': 'function', '_funcname': '_parse',
                  'args': (
                      {'name': 'valu', 'type': 'str', 'desc': 'The timestamp string to parse.', },
                      {'name': 'format', 'type': 'str', 'desc': 'The format string to use for parsing.', },
                      {'name': 'errok', 'type': 'boolean', 'default': False,
                       'desc': 'If set, parsing errors will return `(null)` instead of raising an exception.'}
                  ),
                  'returns': {'type': 'int', 'desc': 'The epoch timestamp for the string.', }}},
        {'name': 'format', 'desc': '''
            Format a Synapse timestamp into a string value using `datetime.strftime()`.

            Examples:
                Format a timestamp into a string::

                    storm> $now=$lib.time.now() $str=$lib.time.format($now, '%A %d, %B %Y') $lib.print($str)

                    Tuesday 14, July 2020

                Format a timestamp into a string using included format string::

                    storm> $now=$lib.time.now() $str=$lib.time.format($now, $lib.time.formats.iso8601) $lib.print($str)

                    2025-10-02T09:34:00Z''',
         'type': {'type': 'function', '_funcname': '_format',
                  'args': (
                      {'name': 'valu', 'type': 'int', 'desc': 'A timestamp in epoch microseconds.', },
                      {'name': 'format', 'type': 'str', 'desc': 'The strftime format string.', },
                  ),
                  'returns': {'type': 'str', 'desc': 'The formatted time string.', }}},
        {'name': 'sleep', 'desc': '''
            Pause the processing of data in the storm query.
            ''',
         'type': {'type': 'function', '_funcname': '_sleep',
                  'args': (
                      {'name': 'valu', 'type': 'int', 'desc': 'The number of seconds to pause for.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'ticker', 'desc': '''
        Periodically pause the processing of data in the storm query.
        ''',
         'type': {'type': 'function', '_funcname': '_ticker',
                  'args': (
                      {'name': 'tick',
                       'desc': 'The amount of time to wait between each tick, in seconds.', 'type': 'int', },
                      {'name': 'count', 'default': None, 'type': 'int',
                       'desc': 'The number of times to pause the query before exiting the loop. '
                               'This defaults to None and will yield forever if not set.', }
                  ),
                  'returns': {'name': 'Yields', 'type': 'int',
                              'desc': 'This yields the current tick count after each time it wakes up.', }}},

        {'name': 'year', 'desc': '''
        Returns the year part of a time value.
        ''',
         'type': {'type': 'function', '_funcname': 'year',
                  'args': (
                      {'name': 'tick', 'desc': 'A time value.', 'type': 'time', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The year part of the time expression.', }}},

        {'name': 'month', 'desc': '''
        Returns the month part of a time value.
        ''',
         'type': {'type': 'function', '_funcname': 'month',
                  'args': (
                      {'name': 'tick', 'desc': 'A time value.', 'type': 'time', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The month part of the time expression.', }}},

        {'name': 'day', 'desc': '''
        Returns the day part of a time value.
        ''',
         'type': {'type': 'function', '_funcname': 'day',
                  'args': (
                      {'name': 'tick', 'desc': 'A time value.', 'type': 'time', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The day part of the time expression.', }}},

        {'name': 'hour', 'desc': '''
        Returns the hour part of a time value.
        ''',
         'type': {'type': 'function', '_funcname': 'hour',
                  'args': (
                      {'name': 'tick', 'desc': 'A time value.', 'type': 'time', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The hour part of the time expression.', }}},

        {'name': 'minute', 'desc': '''
        Returns the minute part of a time value.
        ''',
         'type': {'type': 'function', '_funcname': 'minute',
                  'args': (
                      {'name': 'tick', 'desc': 'A time value.', 'type': 'time', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The minute part of the time expression.', }}},

        {'name': 'second', 'desc': '''
        Returns the second part of a time value.
        ''',
         'type': {'type': 'function', '_funcname': 'second',
                  'args': (
                      {'name': 'tick', 'desc': 'A time value.', 'type': 'time', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The second part of the time expression.', }}},

        {'name': 'dayofweek', 'desc': '''
        Returns the index (beginning with monday as 0) of the day within the week.
        ''',
         'type': {'type': 'function', '_funcname': 'dayofweek',
                  'args': (
                      {'name': 'tick', 'desc': 'A time value.', 'type': 'time', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The index of the day within week.', }}},

        {'name': 'dayofyear', 'desc': '''
        Returns the index (beginning with 0) of the day within the year.
        ''',
         'type': {'type': 'function', '_funcname': 'dayofyear',
                  'args': (
                      {'name': 'tick', 'desc': 'A time value.', 'type': 'time', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The index of the day within year.', }}},

        {'name': 'dayofmonth', 'desc': '''
        Returns the index (beginning with 0) of the day within the month.
        ''',
         'type': {'type': 'function', '_funcname': 'dayofmonth',
                  'args': (
                      {'name': 'tick', 'desc': 'A time value.', 'type': 'time', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The index of the day within month.', }}},

        {'name': 'monthofyear', 'desc': '''
        Returns the index (beginning with 0) of the month within the year.
        ''',
         'type': {'type': 'function', '_funcname': 'monthofyear',
                  'args': (
                      {'name': 'tick', 'desc': 'A time value.', 'type': 'time', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The index of the month within year.', }}},
        {'name': 'toUTC', 'desc': '''
        Adjust an epoch microseconds timestamp to UTC from the given timezone.
        ''',
         'type': {'type': 'function', '_funcname': 'toUTC',
                  'args': (
                      {'name': 'tick', 'desc': 'A time value.', 'type': 'time'},
                      {'name': 'timezone', 'desc': 'A timezone name. See python pytz docs for options.', 'type': 'str'},
                  ),
                  'returns': {'type': 'list', 'desc': 'An ($ok, $valu) tuple.', }}},
        {'name': 'formats.iso8601', 'desc': 'ISO8601 time format string in UTC timezone (Z).', 'type': 'str'},
        {'name': 'formats.iso8601us', 'desc': 'ISO8601 time format string (with microseconds) in UTC timezone (Z).', 'type': 'str'},
        {'name': 'formats.rfc2822', 'desc': 'RFC 2822 time format string in UTC timezone (Z).', 'type': 'str'},
        {'name': 'formats.legacy', 'desc': 'Legacy time format string.', 'type': 'str'},
    )
    _storm_lib_path = ('time',)

    def getObjLocals(self):
        return {
            'now': self._now,
            'toUTC': self.toUTC,
            'fromunix': self._fromunix,
            'parse': self._parse,
            'format': self._format,
            'sleep': self._sleep,
            'ticker': self._ticker,

            'day': self.day,
            'hour': self.hour,
            'year': self.year,
            'month': self.month,
            'minute': self.minute,
            'second': self.second,

            'dayofweek': self.dayofweek,
            'dayofyear': self.dayofyear,
            'dayofmonth': self.dayofmonth,
            'monthofyear': self.monthofyear,

            'formats': {
                'iso8601': '%Y-%m-%dT%H:%M:%SZ',
                'iso8601us': '%Y-%m-%dT%H:%M:%S.%fZ',
                'rfc2822': '%d %b %Y %H:%M:%S UT',
                'legacy': '%Y/%m/%d %H:%M:%S.%f',
            },
        }

    @stormfunc(readonly=True)
    async def toUTC(self, tick, timezone):

        tick = await toprim(tick)
        timezone = await tostr(timezone)

        timetype = self.runt.view.core.model.type('time')

        norm, info = await timetype.norm(tick)
        try:
            return (True, s_time.toUTC(norm, timezone))
        except s_exc.BadArg as e:
            return (False, s_common.excinfo(e))

    @stormfunc(readonly=True)
    def _now(self):
        return s_common.now()

    @stormfunc(readonly=True)
    async def day(self, tick):
        tick = await toprim(tick)
        timetype = self.runt.view.core.model.type('time')
        norm, info = await timetype.norm(tick)
        return s_time.day(norm)

    @stormfunc(readonly=True)
    async def hour(self, tick):
        tick = await toprim(tick)
        timetype = self.runt.view.core.model.type('time')
        norm, info = await timetype.norm(tick)
        return s_time.hour(norm)

    @stormfunc(readonly=True)
    async def year(self, tick):
        tick = await toprim(tick)
        timetype = self.runt.view.core.model.type('time')
        norm, info = await timetype.norm(tick)
        return s_time.year(norm)

    @stormfunc(readonly=True)
    async def month(self, tick):
        tick = await toprim(tick)
        timetype = self.runt.view.core.model.type('time')
        norm, info = await timetype.norm(tick)
        return s_time.month(norm)

    @stormfunc(readonly=True)
    async def minute(self, tick):
        tick = await toprim(tick)
        timetype = self.runt.view.core.model.type('time')
        norm, info = await timetype.norm(tick)
        return s_time.minute(norm)

    @stormfunc(readonly=True)
    async def second(self, tick):
        tick = await toprim(tick)
        timetype = self.runt.view.core.model.type('time')
        norm, info = await timetype.norm(tick)
        return s_time.second(norm)

    @stormfunc(readonly=True)
    async def dayofweek(self, tick):
        tick = await toprim(tick)
        timetype = self.runt.view.core.model.type('time')
        norm, info = await timetype.norm(tick)
        return s_time.dayofweek(norm)

    @stormfunc(readonly=True)
    async def dayofyear(self, tick):
        tick = await toprim(tick)
        timetype = self.runt.view.core.model.type('time')
        norm, info = await timetype.norm(tick)
        return s_time.dayofyear(norm)

    @stormfunc(readonly=True)
    async def dayofmonth(self, tick):
        tick = await toprim(tick)
        timetype = self.runt.view.core.model.type('time')
        norm, info = await timetype.norm(tick)
        return s_time.dayofmonth(norm)

    @stormfunc(readonly=True)
    async def monthofyear(self, tick):
        tick = await toprim(tick)
        timetype = self.runt.view.core.model.type('time')
        norm, info = await timetype.norm(tick)
        return s_time.month(norm) - 1

    @stormfunc(readonly=True)
    async def _format(self, valu, format):
        valu = await toprim(valu)
        format = await tostr(format, noneok=True)
        if format is None:
            raise s_exc.BadArg(mesg='$lib.time.format() requires a format string, not (null).', valu=valu)

        timetype = self.runt.view.core.model.type('time')
        # Give a times string a shot at being normed prior to formatting.
        try:
            norm, _ = await timetype.norm(valu)
        except s_exc.BadTypeValu as e:
            mesg = f'Failed to norm a time value prior to formatting - {str(e)}'
            raise s_exc.BadArg(mesg=mesg, valu=valu,
                               format=format) from None

        if norm in (timetype.futsize, timetype.unksize):
            mesg = 'Cannot format a timestamp for ongoing/unknown time.'
            raise s_exc.BadArg(mesg=mesg, valu=valu, format=format)

        try:
            dt = datetime.datetime(1970, 1, 1) + datetime.timedelta(microseconds=norm)
            ret = dt.strftime(format)
        except Exception as e:
            mesg = f'Error during time format - {str(e)}'
            raise s_exc.StormRuntimeError(mesg=mesg, valu=valu,
                                          format=format) from None
        return ret

    @stormfunc(readonly=True)
    async def _parse(self, valu, format, errok=False):
        valu = await tostr(valu)
        format = await tostr(format, noneok=True)
        if format is None:
            raise s_exc.BadArg(mesg='$lib.time.parse() requires a format string, not (null).', valu=valu)

        errok = await tobool(errok)
        try:
            dt = datetime.datetime.strptime(valu, format)
        except ValueError as e:
            if errok:
                return None
            mesg = f'Error during time parsing - {str(e)}'
            raise s_exc.StormRuntimeError(mesg=mesg, valu=valu,
                                          format=format) from None
        if dt.tzinfo is not None:
            # Convert the aware dt to UTC, then strip off the tzinfo
            dt = dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        return s_time.total_microseconds(dt - s_time.EPOCH)

    @stormfunc(readonly=True)
    async def _sleep(self, valu):
        await self.runt.waitfini(timeout=float(valu))

    async def _ticker(self, tick, count=None):
        if count is not None:
            count = await toint(count)

        tick = float(tick)

        offs = 0
        while True:

            await self.runt.waitfini(timeout=tick)
            yield offs

            offs += 1
            if count is not None and offs == count:
                break

    async def _fromunix(self, secs):

        try:
            valu = await tofloat(secs) * 1000000
        except s_exc.BadCast:
            valu = None

        if valu is None or not math.isfinite(valu):
            mesg = f'Invalid unix epoch time: {s_common.trimText(await torepr(secs))}'
            raise s_exc.BadArg(mesg=mesg)

        return int(valu)

@registry.registerLib
class LibRegx(Lib):
    '''
    A Storm library for searching/matching with regular expressions.
    '''
    _storm_locals = (
        {'name': 'search', 'desc': '''
            Search the given text for the pattern and return the matching groups.

            Note:
                In order to get the matching groups, patterns must use parentheses
                to indicate the start and stop of the regex to return portions of.
                If groups are not used, a successful match will return a empty list
                and a unsuccessful match will return `(null)`.

            Example:
                Extract the matching groups from a piece of text::

                    $m = $lib.regex.search("^([0-9])+.([0-9])+.([0-9])+$", $text)
                    if $m {
                        ($maj, $min, $pat) = $m
                    }''',
         'type': {'type': 'function', '_funcname': 'search',
                  'args': (
                      {'name': 'pattern', 'type': 'str', 'desc': 'The regular expression pattern.', },
                      {'name': 'text', 'type': 'str', 'desc': 'The text to match.', },
                      {'name': 'flags', 'type': 'int', 'desc': 'Regex flags to control the match behavior.',
                       'default': 0},
                  ),
                  'returns': {'type': 'list', 'desc': 'A list of strings for the matching groups in the pattern.', }}},
        {'name': 'findall', 'desc': '''
            Search the given text for the patterns and return a list of matching strings.

            Note:
                If multiple matching groups are specified, the return value is a
                list of lists of strings.

            Example:

                Extract the matching strings from a piece of text::

                    for $x in $lib.regex.findall("G[0-9]{4}", "G0006 and G0001") {
                        $dostuff($x)
                    }
                    ''',
         'type': {'type': 'function', '_funcname': 'findall',
                  'args': (
                      {'name': 'pattern', 'type': 'str', 'desc': 'The regular expression pattern.', },
                      {'name': 'text', 'type': 'str', 'desc': 'The text to match.', },
                      {'name': 'flags', 'type': 'int', 'desc': 'Regex flags to control the match behavior.',
                       'default': 0},
                  ),
                  'returns': {'type': 'list', 'desc': 'A list of lists of strings for the matching groups in the pattern.', }}},
        {'name': 'matches', 'desc': '''
            Check if text matches a pattern.

            Notes:
                This API requires the pattern to match at the start of the string.

            Example:
                Check if the variable matches a expression::

                    if $lib.regex.matches("^[0-9]+.[0-9]+.[0-9]+$", $text) {
                        $lib.print("It's semver! ...probably")
                    }
            ''',
         'type': {'type': 'function', '_funcname': 'matches',
                  'args': (
                      {'name': 'pattern', 'type': 'str', 'desc': 'The regular expression pattern.', },
                      {'name': 'text', 'type': 'str', 'desc': 'The text to match.', },
                      {'name': 'flags', 'type': 'int', 'desc': 'Regex flags to control the match behavior.',
                       'default': 0, },
                  ),
                  'returns': {'type': 'boolean', 'desc': 'True if there is a match, False otherwise.', }}},
        {'name': 'replace', 'desc': '''
            Replace any substrings that match the given regular expression with the specified replacement.

            Example:
                Replace a portion of a string with a new part based on a regex::

                    $norm = $lib.regex.replace("\\sAND\\s", " & ", "Ham and eggs!", $lib.regex.flags.i)
            ''',
         'type': {'type': 'function', '_funcname': 'replace',
                  'args': (
                      {'name': 'pattern', 'type': 'str', 'desc': 'The regular expression pattern.', },
                      {'name': 'replace', 'type': 'str', 'desc': 'The text to replace matching sub strings.', },
                      {'name': 'text', 'type': 'str', 'desc': 'The input text to search/replace.', },
                      {'name': 'flags', 'type': 'int', 'desc': 'Regex flags to control the match behavior.',
                       'default': 0, },
                  ),
                  'returns': {'type': 'str', 'desc': 'The new string with matches replaced.', }}},
        {'name': 'escape', 'desc': '''
            Escape arbitrary strings for use in a regular expression pattern.

            Example:

                Escape node values for use in a regex pattern::

                    for $match in $lib.regex.findall($lib.regex.escape($node.repr()), $mydocument) {
                        // do something with $match
                    }

                Escape node values for use in regular expression filters::

                    it:dev:str~=$lib.regex.escape($node.repr())
                    ''',
         'type': {'type': 'function', '_funcname': 'escape',
                  'args': (
                      {'name': 'text', 'type': 'str', 'desc': 'The text to escape.', },
                  ),
                  'returns': {'type': 'str', 'desc': 'Input string with special characters escaped.', }}},
        {'name': 'flags.i', 'desc': 'Regex flag to indicate that case insensitive matches are allowed.',
         'type': 'int', },
        {'name': 'flags.m', 'desc': 'Regex flag to indicate that multiline matches are allowed.', 'type': 'int', },
    )
    _storm_lib_path = ('regex',)

    def __init__(self, runt, name=()):
        Lib.__init__(self, runt, name=name)
        self.compiled = {}

    def getObjLocals(self):
        return {
            'search': self.search,
            'matches': self.matches,
            'findall': self.findall,
            'replace': self.replace,
            'escape': self.escape,
            'flags': {'i': regex.IGNORECASE,
                      'm': regex.MULTILINE,
                      },
        }

    async def _getRegx(self, pattern, flags):
        lkey = (pattern, flags)
        regx = self.compiled.get(lkey)
        if regx is None:
            try:
                regx = self.compiled[lkey] = regex.compile(pattern, flags=flags)
            except (regex.error, ValueError) as e:
                mesg = f'Error compiling regex pattern: {e}: pattern="{s_common.trimText(pattern)}"'
                raise s_exc.BadArg(mesg=mesg) from None
        return regx

    @stormfunc(readonly=True)
    async def replace(self, pattern, replace, text, flags=0):
        text = await tostr(text)
        flags = await toint(flags)
        pattern = await tostr(pattern)
        replace = await tostr(replace)
        regx = await self._getRegx(pattern, flags)

        try:
            return regx.sub(replace, text)
        except (regex.error, IndexError) as e:
            mesg = f'$lib.regex.replace() error: {e}'
            raise s_exc.BadArg(mesg=mesg) from None

    @stormfunc(readonly=True)
    async def matches(self, pattern, text, flags=0):
        text = await tostr(text)
        flags = await toint(flags)
        pattern = await tostr(pattern)
        regx = await self._getRegx(pattern, flags)
        return regx.match(text) is not None

    @stormfunc(readonly=True)
    async def search(self, pattern, text, flags=0):
        text = await tostr(text)
        flags = await toint(flags)
        pattern = await tostr(pattern)
        regx = await self._getRegx(pattern, flags)

        m = regx.search(text)
        if m is None:
            return None

        return m.groups()

    @stormfunc(readonly=True)
    async def findall(self, pattern, text, flags=0):
        text = await tostr(text)
        flags = await toint(flags)
        pattern = await tostr(pattern)
        regx = await self._getRegx(pattern, flags)
        return regx.findall(text)

    @stormfunc(readonly=True)
    async def escape(self, text):
        text = await tostr(text)
        return regex.escape(text)

@registry.registerLib
class LibCsv(Lib):
    '''
    A Storm Library for interacting with csvtool.
    '''
    _storm_locals = (
        {'name': 'emit', 'desc': 'Emit a `csv:row` event to the Storm runtime for the given args.',
         'type': {'type': 'function', '_funcname': '_libCsvEmit',
                  'args': (
                      {'name': '*args', 'type': 'any', 'desc': 'Items which are emitted as a `csv:row` event.', },
                      {'name': 'table', 'type': 'str', 'default': None,
                       'desc': 'The name of the table to emit data too. Optional.', },
                  ),
                  'returns': {'type': 'null', }}},
    )
    _storm_lib_path = ('csv',)

    def getObjLocals(self):
        return {
            'emit': self._libCsvEmit,
        }

    @stormfunc(readonly=True)
    async def _libCsvEmit(self, *args, table=None):
        row = [await toprim(a) for a in args]
        await self.runt.bus.fire('csv:row', row=row, table=table)

@registry.registerLib
class LibExport(Lib):
    '''
    A Storm Library for exporting data.
    '''
    _storm_lib_path = ('export',)
    _storm_locals = (
        {'name': 'toaxon', 'desc': '''
            Run a query as an export (fully resolving relationships between nodes in the output set)
            and save the resulting stream of packed nodes to the axon.
            ''',
         'type': {'type': 'function', '_funcname': 'toaxon',
                  'args': (
                      {'name': 'query', 'type': 'str', 'desc': 'A query to run as an export.', },
                      {'name': 'opts', 'type': 'dict', 'desc': 'Storm runtime query option params.',
                       'default': None, },
                  ),
                  'returns': {'type': 'list', 'desc': 'Returns a tuple of (size, sha256).', }}},
    )

    def getObjLocals(self):
        return {
            'toaxon': self.toaxon,
        }

    async def toaxon(self, query, opts=None):

        query = await tostr(query)

        opts = await toprim(opts)
        if opts is None:
            opts = {}

        if not isinstance(opts, dict):
            mesg = '$lib.export.toaxon() opts argument must be a dictionary.'
            raise s_exc.BadArg(mesg=mesg)

        opts['user'] = self.runt.user.iden
        opts.setdefault('view', self.runt.view.iden)
        return await self.runt.view.core.exportStormToAxon(query, opts=opts)

@registry.registerLib
class LibFeed(Lib):
    '''
    A Storm Library for feeding bulk nodes into a Cortex.
    '''
    _storm_locals = (
        {'name': 'genr', 'desc': '''
            Yield nodes being added to the graph by adding data in nodes format.

            Notes:
                This is using the Runtimes's View to call addNodes().
                If the generator is not entirely consumed there is no guarantee
                that all of the nodes which should be made by the feed function
                will be made.
            ''',
         'type': {'type': 'function', '_funcname': '_libGenr',
                  'args': (
                      {'name': 'data', 'type': 'prim', 'desc': 'Nodes data to ingest', },
                      {'name': 'reqmeta', 'type': 'boolean', 'desc': 'Require a meta record.',
                       'default': False},
                  ),
                  'returns': {'name': 'Yields', 'type': 'node',
                              'desc': 'Yields Nodes as they are created.', }}},
        {'name': 'ingest', 'desc': '''
            Add nodes to the graph.

            Notes:
                This API will cause errors during node creation and property setting
                to produce warning messages, instead of causing the Storm Runtime
                to be torn down.''',
         'type': {'type': 'function', '_funcname': '_libIngest',
                  'args': (
                      {'name': 'data', 'type': 'prim', 'desc': 'Data to send to the ingest function.', },
                      {'name': 'reqmeta', 'type': 'boolean', 'desc': 'Require a meta record.',
                       'default': False},
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'fromAxon', 'desc': 'Load a syn.nodes formatted export from axon.',
         'type': {'type': 'function', '_funcname': '_fromAxon',
                   'args': (
                       {'name': 'sha256', 'type': 'str', 'desc': 'The sha256 of the file stored in the axon.', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The number of nodes loaded.', }}},
    )
    _storm_lib_path = ('feed',)

    def getObjLocals(self):
        return {
            'genr': self._libGenr,
            'ingest': self._libIngest,
            'fromAxon': self._fromAxon,
        }

    async def _fromAxon(self, sha256):
        '''
        Use the feed API to load a syn.nodes formatted export from the axon.

        Args:
            sha256 (str): The sha256 of the file saved in the axon.

        Returns:
            int: The number of nodes loaded.
        '''
        sha256 = await tostr(sha256)
        opts = {
            'user': self.runt.user.iden,
            'view': self.runt.view.iden,
        }
        return await self.runt.view.core.feedFromAxon(sha256, opts=opts)

    async def _feedCommon(self, data, reqmeta=False):
        data = await tostor(data)

        if reqmeta:
            meta, *data = data
            self.runt.view.core.reqValidExportStormMeta(meta)

        await self.runt.view.core.reqFeedDataAllowed(data, self.runt.user, viewiden=self.runt.view.iden)

        async for node in self.runt.view.addNodes(data, user=self.runt.user):
            yield node

    async def _libGenr(self, data, reqmeta=False):
        async for node in self._feedCommon(data, reqmeta=reqmeta):
            yield node

    async def _libIngest(self, data, reqmeta=False):
        async for node in self._feedCommon(data, reqmeta=reqmeta):
            await asyncio.sleep(0)

@registry.registerLib
class LibPipe(Lib):
    '''
    A Storm library for interacting with non-persistent queues.
    '''
    _storm_locals = (
        {'name': 'gen', 'desc': '''
            Generate and return a Storm Pipe.

            Notes:
                The filler query is run in parallel with $pipe.

            Examples:
                Fill a pipe with a query and consume it with another::

                    $pipe = $lib.pipe.gen(${ $pipe.puts((1, 2, 3)) })

                    for $items in $pipe.slices(size=2) {
                        $dostuff($items)
                    }
            ''',
         'type': {'type': 'function', '_funcname': '_methPipeGen',
                  'args': (
                      {'name': 'filler', 'type': ['str', 'storm:query'],
                       'desc': 'A Storm query to fill the Pipe.', },
                      {'name': 'size', 'type': 'int', 'default': 10000,
                       'desc': 'Maximum size of the pipe.', },
                  ),
                  'returns': {'type': 'pipe', 'desc': 'The pipe containing query results.', }}},
    )

    _storm_lib_path = ('pipe',)

    def getObjLocals(self):
        return {
            'gen': self._methPipeGen,
        }

    @stormfunc(readonly=True)
    async def _methPipeGen(self, filler, size=10000):
        size = await toint(size)
        text = await tostr(filler)

        if size < 1 or size > 10000:
            mesg = '$lib.pipe.gen() size must be 1-10000'
            raise s_exc.BadArg(mesg=mesg)

        pipe = Pipe(self.runt, size)

        opts = {'vars': {'pipe': pipe}}
        query = await self.runt.getStormQuery(text)

        async def coro():
            try:
                async with self.runt.getSubRuntime(query, opts=opts) as runt:
                    async for item in runt.execute():
                        await asyncio.sleep(0)

            except asyncio.CancelledError:  # pragma: no cover
                raise

            except Exception as e:
                await self.runt.warn(f'pipe filler error: {e}', log=False)

            await pipe.close()

        self.runt.schedCoro(coro())

        return pipe

@registry.registerType
class Pipe(StormType):
    '''
    A Storm Pipe provides fast ephemeral queues.
    '''
    _storm_locals = (
        {'name': 'put', 'desc': 'Add a single item to the Pipe.',
         'type': {'type': 'function', '_funcname': '_methPipePut',
                  'args': (
                      {'name': 'item', 'type': 'any', 'desc': 'An object to add to the Pipe.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'puts', 'desc': 'Add a list of items to the Pipe.',
         'type': {'type': 'function', '_funcname': '_methPipePuts',
                  'args': (
                      {'name': 'items', 'type': 'list', 'desc': 'A list of items to add.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'slice', 'desc': 'Return a list of up to size items from the Pipe.',
         'type': {'type': 'function', '_funcname': '_methPipeSlice',
                  'args': (
                      {'name': 'size', 'type': 'int', 'default': 1000,
                       'desc': 'The max number of items to return.', },
                  ),
                  'returns': {'type': 'list', 'desc': 'A list of at least 1 item from the Pipe.', }}},
        {'name': 'slices', 'desc': '''
            Yield lists of up to size items from the Pipe.

            Notes:
                The loop will exit when the Pipe is closed and empty.

            Examples:
                Operation on slices from a pipe one at a time::

                    for $slice in $pipe.slices(1000) {
                        for $item in $slice { $dostuff($item) }
                    }

                Operate on slices from a pipe in bulk::

                    for $slice in $pipe.slices(1000) {
                        $dostuff_batch($slice)
                    }''',
         'type': {'type': 'function', '_funcname': '_methPipeSlices',
                  'args': (
                      {'name': 'size', 'type': 'int', 'default': 1000,
                       'desc': 'The max number of items to yield per slice.', },
                  ),
                  'returns': {'name': 'Yields', 'type': 'any', 'desc': 'Yields objects from the Pipe.', }}},
        {'name': 'size', 'desc': 'Retrieve the number of items in the Pipe.',
         'type': {'type': 'function', '_funcname': '_methPipeSize',
                  'returns': {'type': 'int', 'desc': 'The number of items in the Pipe.', }}},
    )
    _storm_typename = 'pipe'

    def __init__(self, runt, size):
        StormType.__init__(self)
        self.runt = runt

        self.locls.update(self.getObjLocals())
        self.queue = s_queue.Queue(maxsize=size)

    def getObjLocals(self):
        return {
            'put': self._methPipePut,
            'puts': self._methPipePuts,
            'slice': self._methPipeSlice,
            'slices': self._methPipeSlices,
            'size': self._methPipeSize,
        }

    @stormfunc(readonly=True)
    async def _methPipePuts(self, items):
        items = await toprim(items)
        return await self.queue.puts(items)

    @stormfunc(readonly=True)
    async def _methPipePut(self, item):
        item = await toprim(item)
        return await self.queue.put(item)

    async def close(self):
        '''
        Close the pipe for writing.  This will cause
        the slice()/slices() API to return once drained.
        '''
        await self.queue.close()

    async def stormrepr(self):
        size = await self.queue.size()
        return f'{self._storm_typename}: size={size}'

    @stormfunc(readonly=True)
    async def _methPipeSize(self):
        return await self.queue.size()

    @stormfunc(readonly=True)
    async def _methPipeSlice(self, size=1000):

        size = await toint(size)
        if size < 1 or size > 10000:
            mesg = '$pipe.slice() size must be 1-10000'
            raise s_exc.BadArg(mesg=mesg)

        items = await self.queue.slice(size=size)
        if items is None:
            return None

        return List(items)

    @stormfunc(readonly=True)
    async def _methPipeSlices(self, size=1000):
        size = await toint(size)
        if size < 1 or size > 10000:
            mesg = '$pipe.slice() size must be 1-10000'
            raise s_exc.BadArg(mesg=mesg)

        async for items in self.queue.slices(size=size):
            yield List(items)

@registry.registerLib
class LibQueue(Lib):
    '''
    A Storm Library for interacting with persistent Queues in the Cortex.
    '''
    _storm_locals = (
        {'name': 'add', 'desc': 'Add a Queue to the Cortex with a given name.',
         'type': {'type': 'function', '_funcname': '_methQueueAdd',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the Queue to add.', },
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden to assign to the Queue.', 'default': None},
                  ),
                  'returns': {'type': 'queue', }}},
        {'name': 'gen', 'desc': 'Add or get a Queue in a single operation.',
         'type': {'type': 'function', '_funcname': '_methQueueGen',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the Queue to add or get.', },
                  ),
                  'returns': {'type': 'queue', }}},
        {'name': 'del', 'desc': 'Delete a given Queue.',
         'type': {'type': 'function', '_funcname': '_methQueueDel',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden of the Queue to delete.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'get', 'desc': 'Get an existing Queue object by iden.',
         'type': {'type': 'function', '_funcname': '_methQueueGet',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden of the Queue to get.', },
                  ),
                  'returns': {'type': 'queue', 'desc': 'A `queue` object.', }}},
        {'name': 'byname', 'desc': 'Get an existing Queue object by name.',
         'type': {'type': 'function', '_funcname': '_methQueueGetByName',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the Queue to get.', },
                  ),
                  'returns': {'type': 'queue', 'desc': 'A `queue` object.', }}},
        {'name': 'list', 'desc': 'Get a list of the Queues in the Cortex.',
         'type': {'type': 'function', '_funcname': '_methQueueList',
                  'returns': {'type': 'list',
                              'desc': 'A list of Queue definitions the current user is allowed to interact with.', }}},
    )
    _storm_lib_perms = (
        {'perm': ('queue',), 'gate': 'cortex',
         'desc': 'Controls all queue permissions.'},
        {'perm': ('queue', 'add'), 'gate': 'cortex',
         'desc': 'Permits a user to create a Queue.'},
        {'perm': ('queue', 'get'), 'gate': 'queue',
         'desc': 'Permits a user to access a Queue. This allows the user to read from the Queue and remove items from it.'},
        {'perm': ('queue', 'put'), 'gate': 'queue',
         'desc': 'Permits a user to put items into a Queue.'},
        {'perm': ('queue', 'del'), 'gate': 'queue',
         'desc': 'Permits a user to delete a Queue.'},
    )
    _storm_lib_path = ('queue',)

    def getObjLocals(self):
        return {
            'add': self._methQueueAdd,
            'gen': self._methQueueGen,
            'del': self._methQueueDel,
            'get': self._methQueueGet,
            'byname': self._methQueueGetByName,
            'list': self._methQueueList,
        }

    async def _methQueueAdd(self, name, iden=None):
        name = await tostr(name)
        iden = await tostr(iden, noneok=True)

        qdef = {
            'creator': self.runt.user.iden,
            'name': name,
        }

        if iden is not None:
            if not s_common.isguid(iden):
                raise s_exc.BadArg(name='iden', arg=iden, mesg=f'Argument {iden} it not a valid iden.')
            qdef['iden'] = iden

        self.runt.confirm(('queue', 'add'))
        info = await self.runt.view.core.addCoreQueue(qdef)
        iden = info.get('iden')
        return Queue(self.runt, name, iden, info)

    @stormfunc(readonly=True)
    async def _methQueueGet(self, iden):
        iden = await tostr(iden)
        info = await self.runt.view.core.reqCoreQueue(iden)
        name = info.get('name')
        iden = info.get('iden')
        self.runt.confirm(('queue', 'get'), gateiden=iden)
        return Queue(self.runt, name, iden, info)

    @stormfunc(readonly=True)
    async def _methQueueGetByName(self, name):
        name = await tostr(name)
        info = await self.runt.view.core.reqCoreQueueByName(name)
        name = info.get('name')
        iden = info.get('iden')
        self.runt.confirm(('queue', 'get'), gateiden=iden)
        return Queue(self.runt, name, iden, info)

    async def _methQueueGen(self, name):
        name = await tostr(name)
        try:
            return await self._methQueueAdd(name)
        except s_exc.DupName:
            return await self._methQueueGetByName(name)

    async def _methQueueDel(self, iden):
        iden = await tostr(iden)
        if not s_common.isguid(iden):
            raise s_exc.BadArg(name='iden', arg=iden, mesg=f'Argument {iden} it not a valid iden.')

        self.runt.confirm(('queue', 'del'), gateiden=iden)
        await self.runt.view.core.delCoreQueue(iden)

    @stormfunc(readonly=True)
    async def _methQueueList(self):
        retn = []

        qlist = await self.runt.view.core.listCoreQueues()
        for queue in qlist:
            if not self.runt.allowed(('queue', 'get'), gateiden=queue['iden']):
                continue

            retn.append(queue)

        return retn

@registry.registerType
class Queue(StormType):
    '''
    A StormLib API instance of a named channel in the Cortex MultiQueue.
    '''
    _storm_locals = (
        {'name': 'iden', 'desc': 'The iden of the Queue.', 'type': 'str', },
        {'name': 'name', 'desc': 'The name of the Queue.', 'type': 'str', },
        {'name': 'get', 'desc': 'Get a particular item from the Queue.',
         'type': {'type': 'function', '_funcname': '_methQueueGet',
                  'args': (
                      {'name': 'offs', 'type': 'int', 'desc': 'The offset to retrieve an item from.', 'default': 0, },
                      {'name': 'cull', 'type': 'boolean', 'default': True,
                       'desc': 'Culls items up to, but not including, the specified offset.', },
                      {'name': 'wait', 'type': 'boolean', 'default': True,
                       'desc': 'Wait for the offset to be available before returning the item.', },
                  ),
                  'returns': {'type': 'list',
                              'desc': 'A tuple of the offset and the item from the Queue. If wait is false and '
                                      'the offset is not present, null is returned.', }}},
        {'name': 'pop', 'desc': 'Pop an item from the Queue at a specific offset.',
         'type': {'type': 'function', '_funcname': '_methQueuePop',
                  'args': (
                      {'name': 'offs', 'type': 'int', 'default': None,
                        'desc': 'Offset to pop the item from. If not specified, the first item in the Queue will be'
                                ' popped.', },
                      {'name': 'wait', 'type': 'boolean', 'default': False,
                        'desc': 'Wait for an item to be available to pop.'},
                  ),
                  'returns': {'type': 'list',
                              'desc': 'The offset and item popped from the Queue. If there is no item at the '
                                      'offset or the Queue is empty and wait is false, it returns null.', }}},
        {'name': 'put', 'desc': 'Put an item into the Queue.',
         'type': {'type': 'function', '_funcname': '_methQueuePut',
                  'args': (
                      {'name': 'item', 'type': 'prim', 'desc': 'The item being put into the Queue.', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The Queue offset of the item.'}}},
        {'name': 'puts', 'desc': 'Put multiple items into the Queue.',
         'type': {'type': 'function', '_funcname': '_methQueuePuts',
                  'args': (
                      {'name': 'items', 'type': 'list', 'desc': 'The items to put into the Queue.', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The Queue offset of the first item.'}}},
        {'name': 'gets', 'desc': 'Get multiple items from the Queue as a iterator.',
         'type': {'type': 'function', '_funcname': '_methQueueGets',
                  'args': (
                      {'name': 'offs', 'type': 'int', 'desc': 'The offset to retrieve items from.', 'default': 0, },
                      {'name': 'wait', 'type': 'boolean', 'default': True,
                       'desc': 'Wait for the offset to be available before returning the item.', },
                      {'name': 'cull', 'type': 'boolean', 'default': False,
                       'desc': 'Culls items up to, but not including, the specified offset.', },
                      {'name': 'size', 'type': 'int', 'desc': 'The maximum number of items to yield.',
                       'default': None, },
                  ),
                  'returns': {'name': 'Yields', 'type': 'list', 'desc': 'Yields tuples of the offset and item.', }}},
        {'name': 'cull', 'desc': 'Remove items from the Queue up to, and including, the offset.',
         'type': {'type': 'function', '_funcname': '_methQueueCull',
                  'args': (
                      {'name': 'offs', 'type': 'int', 'desc': 'The offset which to cull records from the Queue.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'size', 'desc': 'Get the number of items in the Queue.',
         'type': {'type': 'function', '_funcname': '_methQueueSize',
                  'returns': {'type': 'int', 'desc': 'The number of items in the Queue.', }}},
    )
    _storm_typename = 'queue'
    _ismutable = False

    def __init__(self, runt, name, iden, info):

        StormType.__init__(self)
        self.runt = runt
        self.name = name
        self.iden = iden
        self.info = info

        self.locls.update(self.getObjLocals())
        self.locls['name'] = self.name
        self.locls['iden'] = self.iden

    def __hash__(self):
        return hash((self._storm_typename, self.name))

    def __eq__(self, othr):
        if not isinstance(othr, type(self)):
            return False
        return self.name == othr.name

    def getObjLocals(self):
        return {
            'get': self._methQueueGet,
            'pop': self._methQueuePop,
            'put': self._methQueuePut,
            'puts': self._methQueuePuts,
            'gets': self._methQueueGets,
            'cull': self._methQueueCull,
            'size': self._methQueueSize,
        }

    async def _methQueueCull(self, offs):
        offs = await toint(offs)
        self.runt.confirm(('queue', 'get'), gateiden=self.iden)
        await self.runt.view.core.coreQueueCull(self.iden, offs)

    @stormfunc(readonly=True)
    async def _methQueueSize(self):
        self.runt.confirm(('queue', 'get'), gateiden=self.iden)
        return await self.runt.view.core.coreQueueSize(self.iden)

    async def _methQueueGets(self, offs=0, wait=True, cull=False, size=None):
        wait = await toint(wait)
        offs = await toint(offs)
        size = await toint(size, noneok=True)

        self.runt.confirm(('queue', 'get'), gateiden=self.iden)
        async for item in self.runt.view.core.coreQueueGets(self.iden, offs, cull=cull, wait=wait, size=size):
            yield item

    async def _methQueuePuts(self, items):
        items = await toprim(items)

        self.runt.confirm(('queue', 'put'), gateiden=self.iden)
        return await self.runt.view.core.coreQueuePuts(self.iden, items)

    async def _methQueueGet(self, offs=0, cull=True, wait=True):
        offs = await toint(offs)
        wait = await toint(wait)

        self.runt.confirm(('queue', 'get'), gateiden=self.iden)
        return await self.runt.view.core.coreQueueGet(self.iden, offs, cull=cull, wait=wait)

    async def _methQueuePop(self, offs=None, wait=False):
        offs = await toint(offs, noneok=True)
        wait = await tobool(wait)

        self.runt.confirm(('queue', 'get'), gateiden=self.iden)

        # emulate the old behavior on no argument
        core = self.runt.view.core
        if offs is None:
            async for item in core.coreQueueGets(self.iden, 0, wait=wait):
                return await core.coreQueuePop(self.iden, item[0])
            return

        return await core.coreQueuePop(self.iden, offs)

    async def _methQueuePut(self, item):
        return await self._methQueuePuts((item,))

    async def stormrepr(self):
        return f'{self._storm_typename}: {self.name}'

@registry.registerLib
class LibTelepath(Lib):
    '''
    A Storm Library for making Telepath connections to remote services.
    '''
    _storm_locals = (
        {'name': 'open', 'desc': 'Open and return a Telepath RPC proxy.',
         'type': {'type': 'function', '_funcname': '_methTeleOpen',
                  'args': (
                      {'name': 'url', 'type': 'str', 'desc': 'The Telepath URL to connect to.', },
                  ),
                  'returns': {'type': 'telepath:proxy', 'desc': 'A object representing a Telepath Proxy.', }}},
    )
    _storm_lib_path = ('telepath',)
    _storm_lib_perms = (
        {'perm': ('telepath', 'open'), 'gate': 'cortex',
         'desc': 'Controls the ability to open a telepath URL. USE WITH CAUTION.'},
    )

    def getObjLocals(self):
        return {
            'open': self._methTeleOpen,
        }

    async def _methTeleOpen(self, url):
        url = await tostr(url)
        self.runt.confirm(('telepath', 'open'))
        try:
            return Proxy(self.runt, await self.runt.getTeleProxy(url))
        except s_exc.SynErr:
            raise
        except Exception as e:
            mesg = f'Failed to connect to Telepath service: "{s_urlhelp.sanitizeUrl(url)}" error: {str(e)}'
            raise s_exc.StormRuntimeError(mesg=mesg) from e

@registry.registerType
class Proxy(StormType):
    '''
    Implements the Storm API for a Telepath proxy.

    These can be created via `$lib.telepath.open()`. Storm Service objects
    are also Telepath proxy objects.

    Methods called off of these objects are executed like regular Telepath RMI
    calls.

    An example of calling a method which returns data::

        $prox = $lib.telepath.open($url)
        $result = $prox.doWork($data)
        return ( $result )

    An example of calling a method which is a generator::

        $prox = $lib.telepath.open($url)
        for $item in $prox.genrStuff($data) {
            $doStuff($item)
        }

    A method may only be called from a readonly Storm runtime if the remote
    object marks it readonly safe with `@s_stormtypes.stormfunc(readonly=True)`.

    '''
    _storm_typename = 'telepath:proxy'

    def __init__(self, runt, proxy, path=None):
        StormType.__init__(self, path=path)
        self.runt = runt
        self.proxy = proxy

    async def deref(self, name):

        name = await tostr(name)

        if name[0] == '_':
            mesg = f'No proxy method named {name}'
            raise s_exc.NoSuchName(mesg=mesg, name=name)

        meth = getattr(self.proxy, name, None)

        readonly = False
        info = self.proxy.methinfo.get(name)
        if info is not None:
            readonly = info.get('storm:readonly', False)

        if isinstance(meth, s_telepath.GenrMethod):
            return ProxyGenrMethod(meth, readonly=readonly)

        if isinstance(meth, s_telepath.Method):
            return ProxyMethod(self.runt, meth, readonly=readonly)

    async def stormrepr(self):
        return f'{self._storm_typename}: {self.proxy}'

@registry.registerType
class ProxyMethod(StormType):
    '''
    Implements the call methods for the telepath:proxy.

    An example of calling a method which returns data::

        $prox = $lib.telepath.open($url)
        $result = $prox.doWork($data)
        $doStuff($result)
    '''

    _storm_typename = 'telepath:proxy:method'

    def __init__(self, runt, meth, path=None, readonly=False):
        StormType.__init__(self, path=path)
        self.runt = runt
        self.meth = meth
        self._storm_readonly = readonly
        self._storm_funcpath = meth.name

    async def __call__(self, *args, **kwargs):
        args = await toprim(args)
        kwargs = await toprim(kwargs)
        ret = await self.meth(*args, **kwargs)
        if isinstance(ret, s_telepath.Share):
            self.runt.bus.onfini(ret)
            return Proxy(self.runt, ret)
        return ret

    async def stormrepr(self):
        return f'{self._storm_typename}: {self.meth}'

@registry.registerType
class ProxyGenrMethod(StormType):
    '''
    Implements the generator methods for the telepath:proxy.

    An example of calling a method which is a generator::

        $prox = $lib.telepath.open($url)
        for $item in $prox.genrStuff($data) {
            $doStuff($item)
        }
    '''
    _storm_typename = 'telepath:proxy:genrmethod'

    def __init__(self, meth, path=None, readonly=False):
        StormType.__init__(self, path=path)
        self.meth = meth
        self._storm_readonly = readonly
        self._storm_funcpath = meth.name

    async def __call__(self, *args, **kwargs):
        args = await toprim(args)
        kwargs = await toprim(kwargs)
        async for prim in self.meth(*args, **kwargs):
            yield prim

    async def stormrepr(self):
        return f'{self._storm_typename}: {self.meth}'

# @registry.registerType
class Service(Proxy):

    def __init__(self, runt, ssvc):
        Proxy.__init__(self, runt, None)
        self.ssvc = ssvc
        self.name = ssvc.name

    async def deref(self, name):

        name = await tostr(name)

        try:
            # resolve the current telepath proxy from the service client. the
            # legacy telepath Client had a 10s default ready timeout; preserve
            # it so a down service raises rather than hanging.
            self.proxy = await self.ssvc.proxy(timeout=self.ssvc.readytimeout)
            return await Proxy.deref(self, name)
        except asyncio.TimeoutError:
            mesg = f'Timeout waiting for storm service {self.name}.{name}'
            raise s_exc.StormRuntimeError(mesg=mesg, name=name, service=self.name) from None
        except AttributeError as e:  # pragma: no cover
            # possible client race condition seen in the real world
            mesg = f'Error dereferencing storm service - {self.name}.{name} - {str(e)}'
            raise s_exc.StormRuntimeError(mesg=mesg, name=name, service=self.name) from None

@registry.registerLib
class LibBase64(Lib):
    '''
    A Storm Library for encoding and decoding base64 data.
    '''
    _storm_locals = (
        {'name': 'encode', 'desc': 'Encode a bytes object to a base64 encoded string.',
         'type': {'type': 'function', '_funcname': '_encode',
                  'args': (
                      {'name': 'valu', 'type': 'bytes', 'desc': 'The object to encode.', },
                      {'name': 'urlsafe', 'type': 'boolean', 'default': True,
                       'desc': 'Perform the encoding in a urlsafe manner if true.', },
                  ),
                  'returns': {'type': 'str', 'desc': 'A base64 encoded string.', }}},
        {'name': 'decode', 'desc': 'Decode a base64 string into a bytes object.',
         'type': {'type': 'function', '_funcname': '_decode',
                  'args': (
                      {'name': 'valu', 'type': 'str', 'desc': 'The string to decode.', },
                      {'name': 'urlsafe', 'type': 'boolean', 'default': True,
                       'desc': 'Perform the decoding in a urlsafe manner if true.', },
                  ),
                  'returns': {'type': 'bytes', 'desc': 'A bytes object for the decoded data.', }}},
    )
    _storm_lib_path = ('base64',)

    def getObjLocals(self):
        return {
            'encode': self._encode,
            'decode': self._decode
        }

    @stormfunc(readonly=True)
    async def _encode(self, valu, urlsafe=True):
        urlsafe = await tobool(urlsafe)
        try:
            if urlsafe:
                return base64.urlsafe_b64encode(valu).decode('ascii')
            return base64.b64encode(valu).decode('ascii')
        except TypeError as e:
            mesg = f'Error during base64 encoding - {str(e)}: {s_common.trimText(repr(valu))}'
            raise s_exc.StormRuntimeError(mesg=mesg, urlsafe=urlsafe) from None

    @stormfunc(readonly=True)
    async def _decode(self, valu, urlsafe=True):
        valu = await toprim(valu)
        urlsafe = await tobool(urlsafe)
        try:
            if urlsafe:
                return base64.urlsafe_b64decode(valu)
            return base64.b64decode(valu)
        except (binascii.Error, TypeError) as e:
            mesg = f'Error during base64 decoding - {str(e)}: {s_common.trimText(repr(valu))}'
            raise s_exc.StormRuntimeError(mesg=mesg, urlsafe=urlsafe) from None

@functools.total_ordering
class Prim(StormType):
    '''
    The base type for all Storm primitive values.
    '''

    def __init__(self, valu, path=None):
        StormType.__init__(self, path=path)
        self.valu = valu

    def __int__(self):
        mesg = 'Storm type {__class__.__name__.lower()} cannot be cast to an int'
        raise s_exc.BadCast(mesg)

    def __len__(self):
        name = f'{self.__class__.__module__}.{self.__class__.__name__}'
        raise s_exc.StormRuntimeError(mesg=f'Object {name} does not have a length.', name=name)

    def __eq__(self, othr):
        if not isinstance(othr, type(self)):
            return False
        return self.valu == othr.valu

    def __lt__(self, other):
        if not isinstance(other, type(self)):
            mesg = f"'<' not supported between instance of {self.__class__.__name__} and {other.__class__.__name__}"
            raise TypeError(mesg)
        return self.valu < other.valu

    def value(self):
        return self.valu

    async def iter(self):  # pragma: no cover
        for x in ():
            yield x
        name = f'{self.__class__.__module__}.{self.__class__.__name__}'
        raise s_exc.StormRuntimeError(mesg=f'Object {name} is not iterable.', name=name)

    async def nodes(self):  # pragma: no cover
        for x in ():
            yield x

    async def bool(self):
        return bool(await s_coro.ornot(self.value))

    async def stormrepr(self):  # pragma: no cover
        return f'{self._storm_typename}: {await s_coro.ornot(self.value)}'

@registry.registerType
class Str(Prim):
    '''
    Implements the Storm API for a String object.
    '''
    _storm_locals = (
        {'name': 'split', 'desc': '''
            Split the string into multiple parts based on a separator.

            Example:
                Split a string on the colon character::

                    ($foo, $bar) = $baz.split(":")''',
         'type': {'type': 'function', '_funcname': '_methStrSplit',
                  'args': (
                      {'name': 'text', 'type': 'str', 'desc': 'The text to split the string up with.', },
                      {'name': 'maxsplit', 'type': 'int', 'default': -1, 'desc': 'The max number of splits.', },
                  ),
                  'returns': {'type': 'list', 'desc': 'A list of parts representing the split string.', }}},
        {'name': 'rsplit', 'desc': '''
            Split the string into multiple parts, from the right, based on a separator.

            Example:
                Split a string on the colon character::

                    ($foo, $bar) = $baz.rsplit(":", maxsplit=1)''',
         'type': {'type': 'function', '_funcname': '_methStrRsplit',
                  'args': (
                      {'name': 'text', 'type': 'str', 'desc': 'The text to split the string up with.', },
                      {'name': 'maxsplit', 'type': 'int', 'default': -1, 'desc': 'The max number of splits.', },
                  ),
                  'returns': {'type': 'list', 'desc': 'A list of parts representing the split string.', }}},
        {'name': 'endswith', 'desc': 'Check if a string ends with text.',
         'type': {'type': 'function', '_funcname': '_methStrEndswith',
                  'args': (
                      {'name': 'text', 'type': 'str', 'desc': 'The text to check.', },
                  ),
                  'returns': {'type': 'boolean', 'desc': 'True if the text ends with the string, false otherwise.', }}},
        {'name': 'startswith', 'desc': 'Check if a string starts with text.',
         'type': {'type': 'function', '_funcname': '_methStrStartswith',
                  'args': (
                      {'name': 'text', 'type': 'str', 'desc': 'The text to check.', },
                  ),
                  'returns': {'type': 'boolean',
                              'desc': 'True if the text starts with the string, false otherwise.', }}},
        {'name': 'ljust', 'desc': 'Left justify the string.',
         'type': {'type': 'function', '_funcname': '_methStrLjust',
                  'args': (
                      {'name': 'size', 'type': 'int', 'desc': 'The length of character to left justify.', },
                      {'name': 'fillchar', 'type': 'str', 'default': ' ',
                       'desc': 'The character to use for padding.', },
                  ),
                  'returns': {'type': 'str', 'desc': 'The left justified string.', }}},
        {'name': 'rjust', 'desc': 'Right justify the string.',
         'type': {'type': 'function', '_funcname': '_methStrRjust',
                  'args': (
                      {'name': 'size', 'type': 'int', 'desc': 'The length of character to right justify.', },
                      {'name': 'fillchar', 'type': 'str', 'default': ' ',
                       'desc': 'The character to use for padding.', },
                  ),
                  'returns': {'type': 'str', 'desc': 'The right justified string.', }}},
        {'name': 'encode', 'desc': 'Encoding a string value to bytes.',
         'type': {'type': 'function', '_funcname': '_methEncode',
                  'args': (
                      {'name': 'encoding', 'type': 'str', 'desc': 'Encoding to use. Defaults to utf8.',
                       'default': 'utf8', },
                  ),
                  'returns': {'type': 'bytes', 'desc': 'The encoded string.', }}},
        {'name': 'replace', 'desc': '''
            Replace occurrences of a string with a new string, optionally restricting the number of replacements.

            Example:
                Replace instances of the string "bar" with the string "baz"::

                    $foo.replace('bar', 'baz')''',
         'type': {'type': 'function', '_funcname': '_methStrReplace',
                  'args': (
                      {'name': 'oldv', 'type': 'str', 'desc': 'The value to replace.', },
                      {'name': 'newv', 'type': 'str', 'desc': 'The value to add into the string.', },
                      {'name': 'maxv', 'type': 'int', 'desc': 'The maximum number of occurrences to replace.',
                       'default': None, },
                  ),
                  'returns': {'type': 'str', 'desc': 'The new string with replaced instances.', }}},
        {'name': 'strip', 'desc': '''
            Remove leading and trailing characters from a string.

            Examples:
                Removing whitespace and specific characters::

                    $strippedFoo = $foo.strip()
                    $strippedBar = $bar.strip(asdf)''',
         'type': {'type': 'function', '_funcname': '_methStrStrip',
                  'args': (
                      {'name': 'chars', 'type': 'str', 'default': None,
                       'desc': 'A list of characters to remove. If not specified, whitespace is stripped.', },
                  ),
                  'returns': {'type': 'str', 'desc': 'The stripped string.', }}},
        {'name': 'lstrip', 'desc': '''
            Remove leading characters from a string.

            Examples:
                Removing whitespace and specific characters::

                    $strippedFoo = $foo.lstrip()
                    $strippedBar = $bar.lstrip(w)''',
         'type': {'type': 'function', '_funcname': '_methStrLstrip',
                  'args': (
                      {'name': 'chars', 'type': 'str', 'default': None,
                       'desc': 'A list of characters to remove. If not specified, whitespace is stripped.', },
                  ),
                  'returns': {'type': 'str', 'desc': 'The stripped string.', }}},
        {'name': 'rstrip', 'desc': '''
            Remove trailing characters from a string.

            Examples:
                Removing whitespace and specific characters::

                    $strippedFoo = $foo.rstrip()
                    $strippedBar = $bar.rstrip(asdf)
                ''',
         'type': {'type': 'function', '_funcname': '_methStrRstrip',
                  'args': (
                      {'name': 'chars', 'type': 'str', 'default': None,
                       'desc': 'A list of characters to remove. If not specified, whitespace is stripped.', },
                  ),
                  'returns': {'type': 'str', 'desc': 'The stripped string.', }}},
        {'name': 'lower', 'desc': '''
            Get a lowercased copy of the string.

            Examples:
                Printing a lowercased string::

                    $foo="Duck"
                    $lib.print($foo.lower())''',
         'type': {'type': 'function', '_funcname': '_methStrLower',
                  'returns': {'type': 'str', 'desc': 'The lowercased string.', }}},
        {'name': 'upper', 'desc': '''
                Get a uppercased copy of the string.

                Examples:
                    Printing a uppercased string::

                        $foo="Duck"
                        $lib.print($foo.upper())''',
         'type': {'type': 'function', '_funcname': '_methStrUpper',
                  'returns': {'type': 'str', 'desc': 'The uppercased string.', }}},
        {'name': 'title', 'desc': '''
                Get a title cased copy of the string.

                Examples:
                    Printing a title cased string::

                        $foo="Hello world."
                        $lib.print($foo.title())''',
         'type': {'type': 'function', '_funcname': '_methStrTitle',
                  'returns': {'type': 'str', 'desc': 'The title cased string.', }}},

        {'name': 'slice', 'desc': '''
            Get a substring slice of the string.

            Examples:
                Slice from index to 1 to 5::

                    $x="foobar"
                    $y=$x.slice(1,5)  // "ooba"

                Slice from index 3 to the end of the string::

                    $y=$x.slice(3)  // "bar"
            ''',
         'type': {'type': 'function', '_funcname': '_methStrSlice',
                  'args': (
                      {'name': 'start', 'type': 'int', 'desc': 'The starting character index.'},
                      {'name': 'end', 'type': 'int', 'default': None,
                       'desc': 'The ending character index. If not specified, slice to the end of the string'},
                  ),
                  'returns': {'type': 'str', 'desc': 'The slice substring.'}}},
        {'name': 'reverse', 'desc': '''
        Get a reversed copy of the string.

        Examples:
            Printing a reversed string::

                $foo="foobar"
                $lib.print($foo.reverse())''',
         'type': {'type': 'function', '_funcname': '_methStrReverse',
                  'returns': {'type': 'str', 'desc': 'The reversed string.', }}},

        {'name': 'find', 'desc': '''
            Find the offset of a given string within another.

            Examples:
                Find values in the string `asdf`::

                    $x = asdf
                    $x.find(d) // returns 2
                    $x.find(v) // returns null

            ''',
         'type': {'type': 'function', '_funcname': '_methStrFind',
                  'args': (
                      {'name': 'valu', 'type': 'str', 'desc': 'The substring to find.'},
                  ),
                  'returns': {'type': 'int', 'desc': 'The first offset of substring or null.'}}},
        {'name': 'size', 'desc': 'Return the length of the string.',
         'type': {'type': 'function', '_funcname': '_methStrSize',
                  'returns': {'type': 'int', 'desc': 'The size of the string.', }}},
        {'name': 'format', 'desc': '''
        Format a text string from an existing string.

        Examples:
            Format a string with a fixed argument and a variable::

                $template='Hello {name}, list is {list}!' $list=(1,2,3,4) $new=$template.format(name='Reader', list=$list)

                ''',
         'type': {'type': 'function', '_funcname': '_methStrFormat',
                  'args': (
                      {'name': '**kwargs', 'type': 'any',
                       'desc': 'Keyword values which are substituted into the string.', },
                  ),
                  'returns': {'type': 'str', 'desc': 'The new string.', }}},
        {'name': 'json', 'desc': 'Parse a JSON string and return the deserialized data.',
         'type': {'type': 'function', '_funcname': '_methStrJson', 'args': (),
                  'returns': {'type': 'prim', 'desc': 'The JSON deserialized object.', }}},
        {'name': 'join', 'desc': '''
                Join items into a string using the current string as a separator.

                Examples:
                    Join together a list of strings with a dot separator::

                        storm> $sepr='.' $foo=$sepr.join(('rep', 'vtx', 'tag')) $lib.print($foo)

                        rep.vtx.tag

                    Join values inline together with a dot separator::

                        storm> $foo=('.').join(('rep', 'vtx', 'tag')) $lib.print($foo)

                        rep.vtx.tag''',
         'type': {'type': 'function', '_funcname': '_methStrJoin',
                  'args': (
                      {'name': 'items', 'type': 'list', 'desc': 'A list of items to join together.', },
                  ),
                  'returns': {'type': 'str', 'desc': 'The joined string.', }}},
    )
    _storm_typename = 'str'
    _ismutable = False

    def __init__(self, valu, path=None):
        Prim.__init__(self, valu, path=path)
        self.locls.update(self.getObjLocals())

    def getObjLocals(self):
        return {
            'find': self._methStrFind,
            'size': self._methStrSize,
            'split': self._methStrSplit,
            'rsplit': self._methStrRsplit,
            'endswith': self._methStrEndswith,
            'startswith': self._methStrStartswith,
            'ljust': self._methStrLjust,
            'rjust': self._methStrRjust,
            'encode': self._methEncode,
            'replace': self._methStrReplace,
            'strip': self._methStrStrip,
            'lstrip': self._methStrLstrip,
            'rstrip': self._methStrRstrip,
            'lower': self._methStrLower,
            'upper': self._methStrUpper,
            'title': self._methStrTitle,
            'slice': self._methStrSlice,
            'reverse': self._methStrReverse,
            'format': self._methStrFormat,
            'json': self._methStrJson,
            'join': self._methStrJoin,
        }

    def __int__(self):
        return int(self.value(), 0)

    def __str__(self):
        return self.value()

    def __len__(self):
        return len(self.valu)

    def __hash__(self):
        # As a note, this hash of the typename and the value means that s_stormtypes.Str('foo') != 'foo'
        return hash((self._storm_typename, self.valu))

    def __eq__(self, othr):
        if isinstance(othr, (Str, str)):
            return str(self) == str(othr)
        return False

    async def bool(self):
        return bool(self.valu)

    @stormfunc(readonly=True)
    async def _methStrFind(self, valu):
        text = await tostr(valu)
        retn = self.valu.find(text)
        if retn == -1:
            retn = None
        return retn

    @stormfunc(readonly=True)
    async def _methStrFormat(self, **kwargs):
        text = await kwarg_format(self.valu, **kwargs)
        return text

    @stormfunc(readonly=True)
    async def _methStrSize(self):
        return len(self.valu)

    @stormfunc(readonly=True)
    async def _methEncode(self, encoding='utf8'):
        try:
            return self.valu.encode(encoding)
        except UnicodeEncodeError as e:
            raise s_exc.StormRuntimeError(mesg=f'{e}: {s_common.trimText(repr(self.valu))}') from None

    @stormfunc(readonly=True)
    async def _methStrSplit(self, text, maxsplit=-1):
        maxsplit = await toint(maxsplit)
        return self.valu.split(text, maxsplit=maxsplit)

    @stormfunc(readonly=True)
    async def _methStrRsplit(self, text, maxsplit=-1):
        maxsplit = await toint(maxsplit)
        return self.valu.rsplit(text, maxsplit=maxsplit)

    @stormfunc(readonly=True)
    async def _methStrEndswith(self, text):
        return self.valu.endswith(text)

    @stormfunc(readonly=True)
    async def _methStrStartswith(self, text):
        return self.valu.startswith(text)

    @stormfunc(readonly=True)
    async def _methStrRjust(self, size, fillchar=' '):
        return self.valu.rjust(await toint(size), await tostr(fillchar))

    @stormfunc(readonly=True)
    async def _methStrLjust(self, size, fillchar=' '):
        return self.valu.ljust(await toint(size), await tostr(fillchar))

    @stormfunc(readonly=True)
    async def _methStrReplace(self, oldv, newv, maxv=None):
        if maxv is None:
            return self.valu.replace(oldv, newv)
        else:
            return self.valu.replace(oldv, newv, int(maxv))

    @stormfunc(readonly=True)
    async def _methStrStrip(self, chars=None):
        return self.valu.strip(chars)

    @stormfunc(readonly=True)
    async def _methStrLstrip(self, chars=None):
        return self.valu.lstrip(chars)

    @stormfunc(readonly=True)
    async def _methStrRstrip(self, chars=None):
        return self.valu.rstrip(chars)

    @stormfunc(readonly=True)
    async def _methStrLower(self):
        return self.valu.lower()

    @stormfunc(readonly=True)
    async def _methStrUpper(self):
        return self.valu.upper()

    @stormfunc(readonly=True)
    async def _methStrTitle(self):
        return self.valu.title()

    @stormfunc(readonly=True)
    async def _methStrSlice(self, start, end=None):
        start = await toint(start)

        if end is None:
            return self.valu[start:]

        end = await toint(end)
        return self.valu[start:end]

    @stormfunc(readonly=True)
    async def _methStrReverse(self):
        return self.valu[::-1]

    @stormfunc(readonly=True)
    async def _methStrJson(self):
        return s_json.loads(self.valu)

    @stormfunc(readonly=True)
    async def _methStrJoin(self, items):
        strs = [await tostr(item) async for item in toiter(items)]
        return self.valu.join(strs)

@registry.registerType
class Bytes(Prim):
    '''
    Implements the Storm API for a Bytes object.
    '''
    _storm_locals = (
        {'name': 'decode', 'desc': 'Decode bytes to a string.',
         'type': {'type': 'function', '_funcname': '_methDecode',
                  'args': (
                      {'name': 'encoding', 'type': 'str', 'desc': 'The encoding to use.', 'default': 'utf8', },
                      {'name': 'strict', 'type': 'str', 'default': False,
                       'desc': 'If True, raise an exception on invalid values rather than replacing the character.'},
                  ),
                  'returns': {'type': 'str', 'desc': 'The decoded string.', }}},
        {'name': 'bunzip', 'desc': '''
            Decompress the bytes using bzip2.

            Example:
                Decompress bytes with bzip2::

                    $foo = $mybytez.bunzip()''',
         'type': {'type': 'function', '_funcname': '_methBunzip',
                  'returns': {'type': 'bytes', 'desc': 'Decompressed bytes.', }}},
        {'name': 'gunzip', 'desc': '''
            Decompress the bytes using gzip and return them.

            Example:
                Decompress bytes with bzip2::

                $foo = $mybytez.gunzip()''',
         'type': {'type': 'function', '_funcname': '_methGunzip',
                  'returns': {'type': 'bytes', 'desc': 'Decompressed bytes.', }}},
        {'name': 'bzip', 'desc': '''
            Compress the bytes using bzip2 and return them.

            Example:
                Compress bytes with bzip::

                    $foo = $mybytez.bzip()''',
         'type': {'type': 'function', '_funcname': '_methBzip',
                  'returns': {'type': 'bytes', 'desc': 'The bzip2 compressed bytes.', }}},
        {'name': 'gzip', 'desc': '''
            Compress the bytes using gzip and return them.

            Example:
                Compress bytes with gzip::

                    $foo = $mybytez.gzip()''',
         'type': {'type': 'function', '_funcname': '_methGzip',
                  'returns': {'type': 'bytes', 'desc': 'The gzip compressed bytes.', }}},
        {'name': 'json', 'desc': '''
            Load JSON data from bytes.

            Notes:
                The bytes must be UTF8, UTF16 or UTF32 encoded.

            Example:
                Load bytes to a object::

                    $foo = $mybytez.json()''',
         'type': {'type': 'function', '_funcname': '_methJsonLoad',
                  'args': (
                      {'name': 'encoding', 'type': 'str', 'desc': 'Specify an encoding to use.', 'default': None, },
                      {'name': 'strict', 'type': 'str', 'default': False,
                       'desc': 'If True, raise an exception on invalid string encoding rather than replacing the character.'},
                  ),
                  'returns': {'type': 'prim', 'desc': 'The deserialized object.', }}},

        {'name': 'slice', 'desc': '''
            Slice a subset of bytes from an existing bytes.

            Examples:
                Slice from index to 1 to 5::

                    $subbyts = $byts.slice(1,5)

                Slice from index 3 to the end of the bytes::

                    $subbyts = $byts.slice(3)
            ''',
         'type': {'type': 'function', '_funcname': '_methSlice',
                  'args': (
                      {'name': 'start', 'type': 'int', 'desc': 'The starting byte index.'},
                      {'name': 'end', 'type': 'int', 'default': None,
                       'desc': 'The ending byte index. If not specified, slice to the end.'},
                  ),
                  'returns': {'type': 'bytes', 'desc': 'The slice of bytes.', }}},

        {'name': 'unpack', 'desc': '''
            Unpack structures from bytes using python struct.unpack syntax.

            Examples:
                Unpack 3 unsigned 16 bit integers in little endian format::

                    ($x, $y, $z) = $byts.unpack("<HHH")
            ''',
         'type': {'type': 'function', '_funcname': '_methUnpack',
                  'args': (
                      {'name': 'fmt', 'type': 'str', 'desc': 'A python struck.pack format string.'},
                      {'name': 'offset', 'type': 'int', 'desc': 'An offset to begin unpacking from.', 'default': 0},
                  ),
                  'returns': {'type': 'list', 'desc': 'The unpacked primitive values.', }}},
        {'name': 'xor', 'desc': '''
            Perform an "exclusive or" bitwise operation on the bytes and another set of bytes.

            Notes:
                The key bytes provided as an argument will be repeated as needed until all bytes have been
                xor'd.

                If a string is provided as the key argument, it will be utf8 encoded before being xor'd.

            Examples:
                Perform an xor operation on the bytes in $encoded using the bytes in $key::

                    $decoded = $encoded.xor($key)''',
         'type': {'type': 'function', '_funcname': '_methXor',
                  'args': (
                      {'name': 'key', 'type': ['str', 'bytes'], 'desc': 'The key bytes to perform the xor operation with.'},
                  ),
                  'returns': {'type': 'bytes', 'desc': "The xor'd bytes."}}},
    )
    _storm_typename = 'bytes'
    _ismutable = False

    def __init__(self, valu, path=None):
        Prim.__init__(self, valu, path=path)
        self.locls.update(self.getObjLocals())

    def getObjLocals(self):
        return {
            'xor': self._methXor,
            'decode': self._methDecode,
            'bunzip': self._methBunzip,
            'gunzip': self._methGunzip,
            'bzip': self._methBzip,
            'gzip': self._methGzip,
            'json': self._methJsonLoad,
            'slice': self._methSlice,
            'unpack': self._methUnpack,
        }

    def __len__(self):
        return len(self.valu)

    def __str__(self):
        return self.valu.decode()

    def __hash__(self):
        return hash((self._storm_typename, self.valu))

    def __eq__(self, othr):
        if isinstance(othr, Bytes):
            return self.valu == othr.valu
        return False

    async def bool(self):
        return bool(self.valu)

    async def _storm_copy(self):
        return self

    @stormfunc(readonly=True)
    async def _methSlice(self, start, end=None):
        start = await toint(start)
        if end is None:
            return self.valu[start:]

        end = await toint(end)
        return self.valu[start:end]

    @stormfunc(readonly=True)
    async def _methUnpack(self, fmt, offset=0):
        fmt = await tostr(fmt)
        offset = await toint(offset)
        try:
            return struct.unpack_from(fmt, self.valu, offset=offset)
        except struct.error as e:
            raise s_exc.BadArg(mesg=f'unpack() error: {e}')

    @stormfunc(readonly=True)
    async def _methDecode(self, encoding='utf8', strict=False):
        encoding = await tostr(encoding)
        strict = await tobool(strict)
        errors = 'strict' if strict else 'replace'
        try:
            return self.valu.decode(encoding, errors)
        except UnicodeDecodeError as e:
            raise s_exc.StormRuntimeError(mesg=f'{e}: {s_common.trimText(repr(self.valu))}') from None

    async def _methBunzip(self):
        return bz2.decompress(self.valu)

    @stormfunc(readonly=True)
    async def _methBzip(self):
        return bz2.compress(self.valu)

    async def _methGunzip(self):
        return gzip.decompress(self.valu)

    @stormfunc(readonly=True)
    async def _methGzip(self):
        return gzip.compress(self.valu)

    @stormfunc(readonly=True)
    async def _methJsonLoad(self, encoding=None, strict=False):
        try:
            valu = self.valu
            strict = await tobool(strict)
            errors = 'strict' if strict else 'replace'

            if encoding is None:
                encoding = s_json.detect_encoding(valu)
            else:
                encoding = await tostr(encoding)

            return s_json.loads(valu.decode(encoding, errors))

        except UnicodeDecodeError as e:
            raise s_exc.StormRuntimeError(mesg=f'{e}: {s_common.trimText(repr(valu))}') from None

    @stormfunc(readonly=True)
    async def _methXor(self, key):
        key = await toprim(key)
        if isinstance(key, str):
            key = key.encode()

        if not isinstance(key, bytes):
            raise s_exc.BadArg(mesg='$bytes.xor() key argument must be bytes or a str.')

        if len(key) == 0:
            raise s_exc.BadArg(mesg='$bytes.xor() key length must be greater than 0.')

        arry = bytearray(self.valu)
        keylen = len(key)

        for i in range(len(arry)):
            arry[i] ^= key[i % keylen]

        return bytes(arry)

@registry.registerType
class Dict(Prim):
    '''
    Implements the Storm API for a Dictionary object.
    '''
    _storm_typename = 'dict'
    _ismutable = True

    # When True, return copies of values to prevent mutating the source object.
    _deepcopy_reads = False

    def __len__(self):
        return len(self.valu)

    async def bool(self):
        return bool(self.valu)

    async def _getData(self):
        '''
        Return the underlying dict-like data for read operations.
        '''
        return self.valu

    async def _getValu(self, key, default=s_common.novalu):
        '''
        Return the value for a single key, or `default` if the key is not present.

        Subclasses override this for efficient per-key access or per-key permission
        checks.
        '''
        data = await self._getData()
        return data.get(key, default)

    def _maybeDeepcopy(self, valu):
        if not self._deepcopy_reads:
            return valu
        return s_msgpack.deepcopy(valu, use_list=True)

    async def _storm_copy(self):
        data = await self._getData()
        # Deepcopy each value individually so dicts with tuple keys like UserJson don't blow up
        # from converting the keys to lists.
        try:
            return {k: s_msgpack.deepcopy(v, use_list=True) for k, v in data.items()}
        except s_exc.NotMsgpackSafe:
            return {k: await stormcopy(v) for (k, v) in data.items()}

    async def _storm_contains(self, item):
        item = await toprim(item)
        return (await self._getValu(item)) is not s_common.novalu

    async def _storm_keys(self):
        return list((await self._getData()).keys())

    async def _storm_values(self):
        data = await self._getData()
        if self._deepcopy_reads:
            return [s_msgpack.deepcopy(v, use_list=True) for v in data.values()]
        return list(data.values())

    async def _storm_pop(self, key, default=undef):
        key = await tostr(key)
        valu = await self._getValu(key)

        if valu is s_common.novalu:
            if default is undef:
                mesg = f'Key {key} does not exist in dictionary.'
                raise s_exc.BadArg(mesg=mesg)
            return await toprim(default)

        await self.setitem(key, undef)
        return self._maybeDeepcopy(valu)

    async def _storm_update(self, other):
        if isinstance(other, dict):
            for k, v in other.items():
                await self.setitem(k, v)
            return

        async for k, v in other.iter():
            await self.setitem(k, v)

    async def iter(self):
        for item in tuple((await self._getData()).items()):
            yield self._maybeDeepcopy(item)

    @stormfunc(readonly=True)
    async def setitem(self, name, valu):

        if ismutable(name):
            raise s_exc.BadArg(mesg='Mutable values are not allowed as dictionary keys', name=await torepr(name))

        name = await toprim(name)

        if valu is undef:
            self.valu.pop(name, None)
            return

        self.valu[name] = valu

    async def deref(self, name):
        name = await toprim(name)
        return (await self._getData()).get(name)

    async def value(self, use_list=False):
        data = await self._getData()
        return {await toprim(k): await toprim(v, use_list=use_list) for (k, v) in data.items()}

    async def stormrepr(self):
        data = await self._getData()
        reprs = ["{}: {}".format(await torepr(k), await torepr(v)) for (k, v) in list(data.items())]
        rval = ', '.join(reprs)
        return f'{{{rval}}}'

@registry.registerType
class CmdOpts(Dict):
    '''
    A dictionary like object that holds a reference to a command options namespace.
    ( This allows late-evaluation of command arguments rather than forcing capture )
    '''
    _storm_typename = 'cmdopts'
    _ismutable = False

    def __len__(self):
        valu = vars(self.valu.opts)
        return len(valu)

    def __hash__(self):
        valu = vars(self.valu.opts)
        return hash((self._storm_typename, tuple(valu.items())))

    async def _getData(self):
        return vars(self.valu.opts)

    async def _storm_pop(self, key, default=undef):
        name = await tostr(key)
        mesg = 'CmdOpts may not be modified by the runtime'
        raise s_exc.StormRuntimeError(mesg=mesg, name=name)

    async def _storm_update(self, other):
        mesg = 'CmdOpts may not be modified by the runtime'
        raise s_exc.StormRuntimeError(mesg=mesg)

    @stormfunc(readonly=True)
    async def setitem(self, name, valu):
        # due to self.valu.opts potentially being replaced
        # we disallow setitem() to prevent confusion
        name = await tostr(name)
        mesg = 'CmdOpts may not be modified by the runtime'
        raise s_exc.StormRuntimeError(mesg=mesg, name=name)

    async def deref(self, name):
        name = await tostr(name)
        return getattr(self.valu.opts, name, None)

@registry.registerType
class Set(Prim):
    '''
    Implements the Storm API for a Set object.
    '''
    _storm_locals = (
        {'name': 'add', 'desc': 'Add a item to the set. Each argument is added to the set.',
         'type': {'type': 'function', '_funcname': '_methSetAdd',
                  'args': (
                      {'name': '*items', 'type': 'any', 'desc': 'The items to add to the set.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'has', 'desc': 'Check if a item is a member of the set.',
         'type': {'type': 'function', '_funcname': '_methSetHas',
                  'args': (
                      {'name': 'item', 'type': 'any', 'desc': 'The item to check the set for membership.', },
                  ),
                  'returns': {'type': 'boolean', 'desc': 'True if the item is in the set, false otherwise.', }}},
        {'name': 'rem', 'desc': 'Remove an item from the set.',
         'type': {'type': 'function', '_funcname': '_methSetRem',
                  'args': (
                      {'name': '*items', 'type': 'any', 'desc': 'Items to be removed from the set.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'adds', 'desc': 'Add the contents of a iterable items to the set.',
         'type': {'type': 'function', '_funcname': '_methSetAdds',
                  'args': (
                      {'name': '*items', 'type': 'any', 'desc': 'Iterables items to add to the set.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'rems', 'desc': 'Remove the contents of a iterable object from the set.',
         'type': {'type': 'function', '_funcname': '_methSetRems',
                  'args': (
                      {'name': '*items', 'type': 'any', 'desc': 'Iterables items to remove from the set.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'list', 'desc': 'Get a list of the current members of the set.',
         'type': {'type': 'function', '_funcname': '_methSetList',
                  'returns': {'type': 'list', 'desc': 'A list containing the members of the set.', }}},
        {'name': 'size', 'desc': 'Get the size of the set.',
         'type': {'type': 'function', '_funcname': '_methSetSize',
                  'returns': {'type': 'int', 'desc': 'The size of the set.', }}},
    )
    _storm_typename = 'set'
    _ismutable = True

    def __init__(self, valu, path=None):
        valu = list(valu)
        for item in valu:
            if ismutable(item):
                mesg = f'{repr(item)} is mutable and cannot be used in a set.'
                raise s_exc.BadArg(mesg=mesg)

        Prim.__init__(self, set(valu), path=path)
        self.locls.update(self.getObjLocals())

    def getObjLocals(self):
        return {
            'add': self._methSetAdd,
            'has': self._methSetHas,
            'rem': self._methSetRem,
            'adds': self._methSetAdds,
            'rems': self._methSetRems,
            'list': self._methSetList,
            'size': self._methSetSize,
        }

    async def iter(self):
        for item in self.valu:
            yield item

    def __len__(self):
        return len(self.valu)

    async def _storm_contains(self, item):
        return item in self.valu

    async def bool(self):
        return bool(self.valu)

    async def _methSetSize(self):
        return len(self)

    @stormfunc(readonly=True)
    async def _methSetHas(self, item):
        return item in self.valu

    @stormfunc(readonly=True)
    async def _methSetAdd(self, *items):
        for i in items:
            if ismutable(i):
                mesg = f'{await torepr(i)} is mutable and cannot be used in a set.'
                raise s_exc.BadArg(mesg=mesg)
            self.valu.add(i)

    @stormfunc(readonly=True)
    async def _methSetAdds(self, *items):
        for item in items:
            async for i in toiter(item):
                if ismutable(i):
                    mesg = f'{await torepr(i)} is mutable and cannot be used in a set.'
                    raise s_exc.BadArg(mesg=mesg)
                self.valu.add(i)

    @stormfunc(readonly=True)
    async def _methSetRem(self, *items):
        [self.valu.discard(i) for i in items]

    @stormfunc(readonly=True)
    async def _methSetRems(self, *items):
        for item in items:
            [self.valu.discard(i) async for i in toiter(item)]

    @stormfunc(readonly=True)
    async def _methSetList(self):
        return list(self.valu)

    async def stormrepr(self):
        reprs = [await torepr(k) for k in self.valu]
        rval = ', '.join(reprs)
        return f'{{{rval}}}'

@registry.registerType
class List(Prim):
    '''
    Implements the Storm API for a List instance.
    '''
    _storm_locals = (
        {'name': 'has', 'desc': 'Check if a value is in the list.',
         'type': {'type': 'function', '_funcname': '_methListHas',
                  'args': (
                      {'name': 'valu', 'type': 'any', 'desc': 'The value to check.', },
                  ),
                  'returns': {'type': 'boolean', 'desc': 'True if the item is in the list, false otherwise.', }}},
        {'name': 'pop', 'desc': 'Pop and return the entry at the specified index in the list. If no index is specified, pop the last entry.',
         'type': {'type': 'function', '_funcname': '_methListPop',
                  'args': (
                      {'name': 'index', 'type': 'int', 'desc': 'Index of entry to pop.', 'default': -1},
                  ),
                  'returns': {'type': 'any', 'desc': 'The entry at the specified index in the list.', }}},
        {'name': 'size', 'desc': 'Return the length of the list.',
         'type': {'type': 'function', '_funcname': '_methListSize',
                  'returns': {'type': 'int', 'desc': 'The size of the list.', }}},
        {'name': 'sort', 'desc': 'Sort the list in place.',
         'type': {'type': 'function', '_funcname': '_methListSort',
                  'args': (
                      {'name': 'reverse', 'type': 'boolean', 'desc': 'Sort the list in reverse order.',
                       'default': False},
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'index', 'desc': 'Return a single field from the list by index.',
         'type': {'type': 'function', '_funcname': '_methListIndex',
                  'args': (
                      {'name': 'valu', 'type': 'int', 'desc': 'The list index value.', },
                  ),
                  'returns': {'type': 'any', 'desc': 'The item present in the list at the index position.', }}},
        {'name': 'append', 'desc': 'Append a value to the list.',
         'type': {'type': 'function', '_funcname': '_methListAppend',
                  'args': (
                      {'name': 'valu', 'type': 'any', 'desc': 'The item to append to the list.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'reverse', 'desc': 'Reverse the order of the list in place',
         'type': {'type': 'function', '_funcname': '_methListReverse',
                  'returns': {'type': 'null', }}},
        {'name': 'slice', 'desc': '''
            Get a slice of the list.

            Examples:
                Slice from index to 1 to 5::

                    $x=(f, o, o, b, a, r)
                    $y=$x.slice(1,5)  // (o, o, b, a)

                Slice from index 3 to the end of the list::

                    $y=$x.slice(3)  // (b, a, r)
            ''',
         'type': {'type': 'function', '_funcname': '_methListSlice',
                  'args': (
                      {'name': 'start', 'type': 'int', 'desc': 'The starting index.'},
                      {'name': 'end', 'type': 'int', 'default': None,
                       'desc': 'The ending index. If not specified, slice to the end of the list.'},
                  ),
                  'returns': {'type': 'list', 'desc': 'The slice of the list.'}}},

        {'name': 'extend', 'desc': '''
            Extend a list using another iterable. If `(null)` is provided, this is a no-op.

            Examples:
                Populate a list by extending it with other lists::

                    $list = ()

                    $foo = (f, o, o)
                    $bar = (b, a, r)

                    $list.extend($foo)
                    $list.extend($bar)

                    // $list is now (f, o, o, b, a, r)

                Safely extend a list with a value that may be null::

                    $list = ()

                    $list.extend($attrs.foo.bar.baz)
            ''',
         'type': {'type': 'function', '_funcname': '_methListExtend',
                  'args': (
                      {'name': 'valu', 'type': 'list', 'desc': 'A list or other iterable. If `(null)`, this is a no-op.'},
                  ),
                  'returns': {'type': 'null'}}},
        {'name': 'unique', 'desc': 'Get a copy of the list containing unique items.',
         'type': {'type': 'function', '_funcname': '_methListUnique',
                  'returns': {'type': 'list'}}},
        {'name': 'rem', 'desc': 'Remove a specific item from anywhere in the list.',
         'type': {'type': 'function', '_funcname': '_methListRemove',
                  'args': (
                      {'name': 'item', 'type': 'any', 'desc': 'An item in the list.'},
                      {'name': 'all', 'type': 'boolean', 'default': False,
                       'desc': 'Remove all instances of item from the list.'},
                  ),
                  'returns': {'type': 'boolean', 'desc': 'Boolean indicating if the item was removed from the list.'}}},
    )
    _storm_typename = 'list'
    _ismutable = True

    def __init__(self, valu, path=None):
        Prim.__init__(self, valu, path=path)
        self.locls.update(self.getObjLocals())

    def getObjLocals(self):
        return {
            'has': self._methListHas,
            'pop': self._methListPop,
            'size': self._methListSize,
            'sort': self._methListSort,
            'index': self._methListIndex,
            'append': self._methListAppend,
            'reverse': self._methListReverse,
            'slice': self._methListSlice,
            'extend': self._methListExtend,
            'unique': self._methListUnique,
            'rem': self._methListRemove,
        }

    @stormfunc(readonly=True)
    async def setitem(self, name, valu):

        indx = await toint(name)

        if valu is undef:
            try:
                self.valu.pop(indx)
            except IndexError:
                pass
            return

        self.valu[indx] = valu

    async def _storm_copy(self):
        try:
            return s_msgpack.deepcopy(self.valu, use_list=True)
        except s_exc.NotMsgpackSafe:
            return [await stormcopy(v) for v in self.valu]

    async def _storm_contains(self, item):
        return await self._methListHas(item)

    async def _derefGet(self, name):
        return await self._methListIndex(name)

    def __len__(self):
        return len(self.valu)

    async def bool(self):
        return bool(self.valu)

    @stormfunc(readonly=True)
    async def _methListHas(self, valu):
        if valu in self.valu:
            return True

        prim = await toprim(valu)
        if prim == valu:
            return False

        return prim in self.valu

    @stormfunc(readonly=True)
    async def _methListPop(self, index=-1):
        index = await toint(index)
        try:
            return self.valu.pop(index)
        except IndexError as exc:
            mesg = str(exc)
            raise s_exc.StormRuntimeError(mesg=mesg)

    @stormfunc(readonly=True)
    async def _methListAppend(self, valu):
        '''
        '''
        self.valu.append(valu)

    @stormfunc(readonly=True)
    async def _methListIndex(self, valu):
        indx = await toint(valu)
        try:
            return self.valu[indx]
        except IndexError as e:
            raise s_exc.StormRuntimeError(mesg=str(e), valurepr=await self.stormrepr(),
                                          len=len(self.valu), indx=indx) from None

    @stormfunc(readonly=True)
    async def _methListReverse(self):
        self.valu.reverse()

    @stormfunc(readonly=True)
    async def _methListSort(self, reverse=False):
        reverse = await tobool(reverse, noneok=True)
        try:
            self.valu.sort(reverse=reverse)
        except TypeError as e:
            raise s_exc.StormRuntimeError(mesg=f'Error sorting list: {str(e)}',
                                          valurepr=await self.stormrepr()) from None

    @stormfunc(readonly=True)
    async def _methListSize(self):
        return len(self)

    async def _methListSlice(self, start, end=None):
        start = await toint(start)

        if end is None:
            return self.valu[start:]

        end = await toint(end)
        return self.valu[start:end]

    async def _methListExtend(self, valu):
        async for item in toiter(valu, noneok=True):
            self.valu.append(item)

    async def value(self, use_list=False):
        if use_list:
            return [await toprim(v, use_list=use_list) for v in self.valu]
        return tuple([await toprim(v, use_list=use_list) for v in self.valu])

    async def iter(self):
        for item in self.valu:
            yield item

    @stormfunc(readonly=True)
    async def _methListUnique(self):
        ret = []
        checkret = []

        for val in self.valu:
            try:
                _cval = await toprim(val)
            except s_exc.NoSuchType:
                _cval = val
            if _cval in checkret:
                continue
            checkret.append(_cval)
            ret.append(val)
        return ret

    async def _methListRemove(self, item, all=False):
        item = await toprim(item, use_list=True)
        all = await tobool(all)

        if item not in self.valu:
            return False

        while item in self.valu:
            self.valu.remove(item)

            if not all:
                break

        return True

    async def stormrepr(self):
        reprs = [await torepr(k) for k in self.valu]
        rval = ', '.join(reprs)
        return f'[{rval}]'

def toReadOnly(valu):
    '''
    Wrap a python dict/list/tuple in a deeply read-only Storm Dict/List. Other values are returned as is.
    '''
    if isinstance(valu, dict):
        return ReadOnlyDict(valu)

    if isinstance(valu, (list, tuple)):
        return ReadOnlyList(valu)

    return valu

def _roerr():
    mesg = 'This value is read-only and cannot be modified. Use $lib.copy() to get a mutable copy.'
    return s_exc.StormRuntimeError(mesg=mesg)

def _toHashable(valu):
    if isinstance(valu, dict):
        return frozenset((k, _toHashable(v)) for k, v in valu.items())

    if isinstance(valu, (list, tuple)):
        return tuple(_toHashable(v) for v in valu)

    return valu

@registry.registerType
class ReadOnlyDict(Dict):
    '''
    A read-only dictionary. Setting or removing a key, including in any nested dictionary or list, raises an error.
    Use $lib.copy() to get a mutable copy.
    '''
    _storm_typename = 'dict:readonly'
    _ismutable = False

    def __hash__(self):
        return hash((self._storm_typename, _toHashable(self.valu)))

    @stormfunc(readonly=True)
    async def setitem(self, name, valu):
        raise _roerr()

    async def _storm_pop(self, key, default=undef):
        raise _roerr()

    async def _storm_update(self, other):
        raise _roerr()

    async def _storm_values(self):
        return [toReadOnly(v) for v in (await self._getData()).values()]

    async def deref(self, name):
        return toReadOnly(await Dict.deref(self, name))

    async def iter(self):
        for name, valu in tuple((await self._getData()).items()):
            yield name, toReadOnly(valu)

@registry.registerType
class ReadOnlyList(List):
    '''
    A read-only list. It supports the non-modifying operations of a list, such as indexing, iteration, size(), and
    has(). Methods that would modify it, including in any nested dictionary or list, raise an error. Use $lib.copy()
    to get a mutable copy.
    '''
    _storm_typename = 'list:readonly'
    _storm_locals = ()
    _ismutable = False

    def __hash__(self):
        return hash((self._storm_typename, _toHashable(self.valu)))

    @stormfunc(readonly=True)
    async def setitem(self, name, valu):
        raise _roerr()

    @stormfunc(readonly=True)
    async def _methListPop(self, index=-1):
        raise _roerr()

    @stormfunc(readonly=True)
    async def _methListAppend(self, valu):
        raise _roerr()

    @stormfunc(readonly=True)
    async def _methListReverse(self):
        raise _roerr()

    @stormfunc(readonly=True)
    async def _methListSort(self, reverse=False):
        raise _roerr()

    @stormfunc(readonly=True)
    async def _methListExtend(self, valu):
        raise _roerr()

    @stormfunc(readonly=True)
    async def _methListRemove(self, item, all=False):
        raise _roerr()

    @stormfunc(readonly=True)
    async def _methListIndex(self, valu):
        return toReadOnly(await List._methListIndex(self, valu))

    @stormfunc(readonly=True)
    async def _methListSlice(self, start, end=None):
        return await toprim(await List._methListSlice(self, start, end), use_list=True)

    @stormfunc(readonly=True)
    async def _methListUnique(self):
        return await toprim(await List._methListUnique(self), use_list=True)

    async def iter(self):
        for valu in self.valu:
            yield toReadOnly(valu)

@registry.registerType
class Bool(Prim):
    '''
    Implements the Storm API for a boolean instance.
    '''
    _storm_typename = 'boolean'
    _ismutable = False

    def __str__(self):
        return str(self.value()).lower()

    def __int__(self):
        return int(self.value())

    def __hash__(self):
        return hash((self._storm_typename, self.value()))

    async def bool(self):
        return bool(self.valu)

@registry.registerType
class Number(Prim):
    '''
    Implements the Storm API for a Number instance.

    Storm Numbers are high precision fixed point decimals corresponding to the
    the hugenum storage type.
    '''
    _storm_locals = (
        {'name': 'scaleb', 'desc': '''
            Return the number multiplied by 10**other.

            Example:
                Multiply the value by 10**-18::

                    $baz.scaleb(-18)''',
         'type': {'type': 'function', '_funcname': '_methScaleb',
                  'args': (
                      {'name': 'other', 'type': 'int', 'desc': 'The amount to adjust the exponent.', },
                  ),
                  'returns': {'type': 'number', 'desc': 'The exponent adjusted number.', }}},
        {'name': 'toint', 'desc': '''
            Return the number as an integer.

            By default, decimal places will be truncated. Optionally, rounding rules
            can be specified by providing the name of a Python decimal rounding mode
            to the 'rounding' argument.

            Example:
                Round the value stored in $baz up instead of truncating::

                    $baz.toint(rounding=ROUND_UP)''',
         'type': {'type': 'function', '_funcname': '_methToInt',
                  'args': (
                      {'name': 'rounding', 'type': 'str', 'default': None,
                       'desc': 'An optional rounding mode to use.', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The number as an integer.', }}},
        {'name': 'tostr', 'desc': 'Return the number as a string.',
         'type': {'type': 'function', '_funcname': '_methToStr',
                  'returns': {'type': 'str', 'desc': 'The number as a string.', }}},
        {'name': 'tofloat', 'desc': 'Return the number as a float.',
         'type': {'type': 'function', '_funcname': '_methToFloat',
                  'returns': {'type': 'float', 'desc': 'The number as a float.', }}},
    )
    _storm_typename = 'number'
    _ismutable = False

    def __init__(self, valu, path=None):
        try:
            valu = s_common.hugenum(valu)
        except (TypeError, decimal.DecimalException) as e:
            mesg = f'Failed to make number from {s_common.trimText(repr(valu))}'
            raise s_exc.BadCast(mesg=mesg) from e

        Prim.__init__(self, valu, path=path)
        self.locls.update(self.getObjLocals())

    def getObjLocals(self):
        return {
            'toint': self._methToInt,
            'tostr': self._methToStr,
            'tofloat': self._methToFloat,
            'scaleb': self._methScaleb,
        }

    @stormfunc(readonly=True)
    async def _methScaleb(self, other):
        newv = s_common.hugescaleb(self.value(), await toint(other))
        return Number(newv)

    @stormfunc(readonly=True)
    async def _methToInt(self, rounding=None):
        if rounding is None:
            return int(self.valu)

        try:
            return int(self.valu.quantize(decimal.Decimal('1'), rounding=rounding))
        except TypeError as e:
            raise s_exc.StormRuntimeError(mesg=f'Error rounding number: {str(e)}',
                                          valurepr=await self.stormrepr()) from None

    @stormfunc(readonly=True)
    async def _methToStr(self):
        return str(self.valu)

    @stormfunc(readonly=True)
    async def _methToFloat(self):
        return float(self.valu)

    def __str__(self):
        return format(self.value(), 'f')

    def __int__(self):
        return int(self.value())

    def __float__(self):
        return float(self.value())

    def __hash__(self):
        return hash(self.value())

    def __eq__(self, othr):
        if isinstance(othr, float):
            othr = s_common.hugenum(othr)
            return self.value() == othr
        elif isinstance(othr, Number):
            return self.value() == othr.value()

        return self.value() == othr

    def __lt__(self, othr):
        if isinstance(othr, float):
            othr = s_common.hugenum(othr)
            return self.value() < othr
        elif isinstance(othr, (int, decimal.Decimal)):
            return self.value() < othr
        elif isinstance(othr, Number):
            return self.value() < othr.value()

        mesg = f"comparison not supported between instance of {self.__class__.__name__} and {othr.__class__.__name__}"
        raise TypeError(mesg)

    def __add__(self, othr):
        if isinstance(othr, float):
            othr = s_common.hugenum(othr)
            return Number(s_common.hugeadd(self.value(), othr))
        elif isinstance(othr, (int, decimal.Decimal)):
            return Number(s_common.hugeadd(self.value(), othr))
        elif isinstance(othr, Number):
            return Number(s_common.hugeadd(self.value(), othr.value()))

        mesg = f"'+' not supported between instance of {self.__class__.__name__} and {othr.__class__.__name__}"
        raise TypeError(mesg)

    __radd__ = __add__

    def __sub__(self, othr):
        if isinstance(othr, float):
            othr = s_common.hugenum(othr)
            return Number(s_common.hugesub(self.value(), othr))
        elif isinstance(othr, (int, decimal.Decimal)):
            return Number(s_common.hugesub(self.value(), othr))
        elif isinstance(othr, Number):
            return Number(s_common.hugesub(self.value(), othr.value()))

        mesg = f"'-' not supported between instance of {self.__class__.__name__} and {othr.__class__.__name__}"
        raise TypeError(mesg)

    def __rsub__(self, othr):
        othr = Number(othr)
        return othr.__sub__(self)

    def __mul__(self, othr):
        if isinstance(othr, float):
            othr = s_common.hugenum(othr)
            return Number(s_common.hugemul(self.value(), othr))
        elif isinstance(othr, (int, decimal.Decimal)):
            return Number(s_common.hugemul(self.value(), othr))
        elif isinstance(othr, Number):
            return Number(s_common.hugemul(self.value(), othr.value()))

        mesg = f"'*' not supported between instance of {self.__class__.__name__} and {othr.__class__.__name__}"
        raise TypeError(mesg)

    __rmul__ = __mul__

    def __truediv__(self, othr):
        if isinstance(othr, float):
            othr = s_common.hugenum(othr)
            return Number(s_common.hugediv(self.value(), othr))
        elif isinstance(othr, (int, decimal.Decimal)):
            return Number(s_common.hugediv(self.value(), othr))
        elif isinstance(othr, Number):
            return Number(s_common.hugediv(self.value(), othr.value()))

        mesg = f"'/' not supported between instance of {self.__class__.__name__} and {othr.__class__.__name__}"
        raise TypeError(mesg)

    def __rtruediv__(self, othr):
        othr = Number(othr)
        return othr.__truediv__(self)

    def __pow__(self, othr):
        if isinstance(othr, float):
            othr = s_common.hugenum(othr)
            return Number(s_common.hugepow(self.value(), othr))
        elif isinstance(othr, (int, decimal.Decimal)):
            return Number(s_common.hugepow(self.value(), othr))
        elif isinstance(othr, Number):
            return Number(s_common.hugepow(self.value(), othr.value()))

        mesg = f"'**' not supported between instance of {self.__class__.__name__} and {othr.__class__.__name__}"
        raise TypeError(mesg)

    def __rpow__(self, othr):
        othr = Number(othr)
        return othr.__pow__(self)

    def __mod__(self, othr):
        if isinstance(othr, float):
            othr = s_common.hugenum(othr)
            return Number(s_common.hugemod(self.value(), othr)[1])
        elif isinstance(othr, (int, decimal.Decimal)):
            return Number(s_common.hugemod(self.value(), othr)[1])
        elif isinstance(othr, Number):
            return Number(s_common.hugemod(self.value(), othr.value())[1])

        mesg = f"'%' not supported between instance of {self.__class__.__name__} and {othr.__class__.__name__}"
        raise TypeError(mesg)

    def __rmod__(self, othr):
        othr = Number(othr)
        return othr.__mod__(self)

    async def stormrepr(self):
        return str(self.value())

@registry.registerType
class GlobalVars(Dict):
    '''
    The Storm deref/setitem/iter convention on top of global vars information.
    '''
    _storm_typename = 'global:vars'
    _ismutable = True
    _deepcopy_reads = True

    def __init__(self, path=None):
        Prim.__init__(self, None, path=path)

    def __len__(self):
        mesg = f'{self._storm_typename} does not support length calculation.'
        raise s_exc.StormRuntimeError(mesg=mesg)

    async def _getData(self):
        return {k: v async for (k, v) in self.iter()}

    async def _getValu(self, key, default=s_common.novalu):
        key = await tostr(key)
        runt = s_scope.get('runt')
        runt.confirm(('globals', 'get', key))
        return await runt.view.core.getStormVar(key, default=default)

    async def deref(self, name):
        name = await tostr(name)
        runt = s_scope.get('runt')
        runt.confirm(('globals', 'get', name))
        if (valu := await runt.view.core.getStormVar(name)) is not None:
            return s_msgpack.deepcopy(valu, use_list=True)

    async def setitem(self, name, valu):
        name = await tostr(name)
        runt = s_scope.get('runt')

        if valu is undef:
            runt.confirm(('globals', 'del', name))
            await runt.view.core.popStormVar(name)
            return

        runt.confirm(('globals', 'set', name))
        valu = await toprim(valu)
        await runt.view.core.setStormVar(name, valu)

    async def iter(self):
        runt = s_scope.get('runt')
        async for name, valu in runt.view.core.itemsStormVar():
            if runt.allowed(('globals', 'get', name)):
                yield name, s_msgpack.deepcopy(valu, use_list=True)
            await asyncio.sleep(0)

@registry.registerType
class EnvVars(Dict):
    '''
    The Storm deref/iter convention on top of environment vars information.
    '''
    _storm_typename = 'environment:vars'
    _ismutable = False

    def __init__(self, path=None):
        Prim.__init__(self, None, path=path)

    def __len__(self):
        runt = s_scope.get('runt')
        runt.reqAdmin(mesg='$lib.env requires admin privileges.')
        return sum(1 for k in os.environ if k.startswith('SYN_STORM_ENV_'))

    async def _getData(self):
        return {k: v async for (k, v) in self.iter()}

    async def _storm_contains(self, item):
        item = await tostr(item)
        runt = s_scope.get('runt')
        runt.reqAdmin(mesg='$lib.env requires admin privileges.')

        if not item.startswith('SYN_STORM_ENV_'):
            mesg = f'Environment variable must start with SYN_STORM_ENV_ : {item}'
            raise s_exc.BadArg(mesg=mesg)

        valu = os.getenv(item, default=s_common.novalu)
        return valu is not s_common.novalu

    async def _storm_pop(self, key, default=undef):
        mesg = '$lib.env may not be modified by the runtime'
        raise s_exc.StormRuntimeError(mesg=mesg)

    async def _storm_update(self, other):
        mesg = '$lib.env may not be modified by the runtime'
        raise s_exc.StormRuntimeError(mesg=mesg)

    @stormfunc(readonly=True)
    async def setitem(self, name, valu):
        mesg = '$lib.env may not be modified by the runtime'
        raise s_exc.StormRuntimeError(mesg=mesg)

    @stormfunc(readonly=True)
    async def deref(self, name):
        runt = s_scope.get('runt')
        runt.reqAdmin(mesg='$lib.env requires admin privileges.')
        name = await tostr(name)

        if not name.startswith('SYN_STORM_ENV_'):
            mesg = f'Environment variable must start with SYN_STORM_ENV_ : {name}'
            raise s_exc.BadArg(mesg=mesg)

        return os.getenv(name)

    @stormfunc(readonly=True)
    async def iter(self):
        runt = s_scope.get('runt')
        runt.reqAdmin(mesg='$lib.env requires admin privileges.')

        for name, valu in list(os.environ.items()):
            await asyncio.sleep(0)

            if name.startswith('SYN_STORM_ENV_'):
                yield name, valu

@registry.registerType
class RuntVars(Dict):
    '''
    The Storm deref/setitem/iter convention on top of runtime vars information.
    '''
    _storm_typename = 'runtime:vars'
    _ismutable = True

    def __init__(self, path=None):
        Prim.__init__(self, None, path=path)

    def __len__(self):
        runt = s_scope.get('runt')
        return len(runt.vars)

    async def _getData(self):
        runt = s_scope.get('runt')
        return runt.vars

    @stormfunc(readonly=True)
    async def deref(self, name):
        name = await tostr(name)
        runt = s_scope.get('runt')
        return runt.getVar(name)

    @stormfunc(readonly=True)
    async def setitem(self, name, valu):
        name = await tostr(name)
        runt = s_scope.get('runt')

        if name in ('lib', 'node', 'path'):
            raise s_exc.StormRuntimeError(mesg=f'Assignment to reserved variable ${name} is not allowed.')

        if valu is undef:
            await runt.popVar(name)
            return

        await runt.setVar(name, valu)

@registry.registerType
class Query(Prim):
    '''
    A storm primitive representing an embedded query.
    '''
    _storm_locals = (
        {'name': 'exec', 'desc': '''
            Execute the Query in a sub-runtime.

            Notes:
                The `.exec()` method can return a value if the Storm query
                contains a `return( ... )` statement in it.''',
         'type': {'type': 'function', '_funcname': '_methQueryExec',
                  'returns': {'type': ['null', 'any'],
                              'desc': 'A value specified with a return statement, or none.', }}},
        {'name': 'size',
         'desc': 'Execute the Query in a sub-runtime and return the number of nodes yielded.',
         'type': {'type': 'function', '_funcname': '_methQuerySize',
                  'args': (
                      {'name': 'limit', 'type': 'int', 'default': 1000,
                       'desc': 'Limit the maximum number of nodes produced by the query.', },
                  ),
                  'returns': {'type': 'int',
                              'desc': 'The number of nodes yielded by the query.', }}},
        {'name': 'text', 'desc': 'The Storm text of the embedded query.', 'type': 'str', },
    )

    _storm_typename = 'storm:query'

    def __init__(self, text, varz, runt, path=None, origin=None):

        Prim.__init__(self, text, path=path)

        self.text = text
        self.varz = varz
        self.runt = runt
        self.origin = origin

        self.locls.update(self.getObjLocals())

    def getObjLocals(self):
        return {
            'exec': self._methQueryExec,
            'size': self._methQuerySize,
            'text': self.text,
        }

    def __str__(self):
        return self.text

    async def _storm_copy(self):
        return Query(self.text, dict(self.varz), self.runt, path=self.path, origin=self.origin)

    async def _getRuntGenr(self):
        opts = {'vars': self.varz}
        query = await self.runt.getStormQuery(self.text)
        async with self.runt.getCmdRuntime(query, opts=opts) as runt:
            runt.storm_origin = self.origin
            async for item in runt.execute():
                yield item

    async def nodes(self):
        async with contextlib.aclosing(self._getRuntGenr()) as genr:
            async for node, path in genr:
                yield node

    async def iter(self):
        async for node, path in self._getRuntGenr():
            yield Node(node)

    @stormfunc(readonly=True)
    async def _methQueryExec(self):
        logger.info(f'Executing storm query via exec() {{{self.text}}} as [{self.runt.user.name}]')
        try:
            async for item in self._getRuntGenr():
                await asyncio.sleep(0)
        except s_stormctrl.StormReturn as e:
            return e.item
        except asyncio.CancelledError:  # pragma: no cover
            raise

    @stormfunc(readonly=True)
    async def _methQuerySize(self, limit=1000):
        limit = await toint(limit)

        logger.info(f'Executing storm query via size(limit={limit}) {{{self.text}}} as [{self.runt.user.name}]')
        size = 0
        try:
            async for item in self._getRuntGenr():
                size += 1
                if size >= limit:
                    break
                await asyncio.sleep(0)

        except s_stormctrl.StormReturn as e:
            pass
        except asyncio.CancelledError:  # pragma: no cover
            raise
        return size

    async def stormrepr(self):
        return f'{self._storm_typename}: "{self.text}"'

@registry.registerType
class NodeProps(Dict):
    '''
    A Storm Primitive representing the properties on a Node.
    '''
    _storm_typename = 'node:props'
    _ismutable = True
    _deepcopy_reads = True

    def __init__(self, node, path=None):
        Prim.__init__(self, node, path=path)
        self.locls.update(self.getObjLocals())

    def __len__(self):
        return len(self.valu.getProps())

    async def _getData(self):
        return self.valu.getProps()

    async def _getValu(self, key, default=s_common.novalu):
        return self.valu.get(await tostr(key), defv=default)

    async def deref(self, name):
        name = await tostr(name)
        prop = self.valu.form.reqProp(name)

        valu, virts = self.valu.getWithVirts(name)
        if valu is None:
            return

        return prop.type.tostorm(valu, virts=virts)

    async def setitem(self, name, valu):
        '''
        Set a property on a Node.

        Args:
            name (str): The name of the property to set.
            valu: The value being set.

        Raises:
            s_exc:NoSuchProp: If the property being set is not valid for the node.
            s_exc.BadTypeValu: If the value of the property fails to normalize.
        '''
        name = await tostr(name)

        formprop = self.valu.form.prop(name)
        if formprop is None:
            mesg = f'No prop {self.valu.form.name}:{name}'
            raise s_exc.NoSuchProp(mesg=mesg, name=name, form=self.valu.form.name)

        gateiden = self.valu.view.wlyr.iden

        if valu is undef:
            confirm(formprop.delperm, gateiden=gateiden)
            await self.valu.pop(name)
            return

        valu = await tostor(valu)
        confirm(formprop.setperm, gateiden=gateiden)
        return await self.valu.set(name, valu)

    async def iter(self):
        # Make copies of property values since array types are mutable
        items = tuple((key, copy.deepcopy(valu)) for key, valu in self.valu.getProps().items())
        for item in items:
            yield item

@registry.registerType
class NodeData(Prim):
    '''
    A Storm Primitive representing the NodeData stored for a Node.
    '''
    _storm_locals = (
        {'name': 'has', 'desc': 'Check if the Node data has the given key set on it',
         'type': {'type': 'function', '_funcname': '_hasNodeData',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'Name of the data to check for.', },
                  ),
                  'returns': {'type': 'boolean', 'desc': 'True if the key is found, otherwise false.', }}},
        {'name': 'get', 'desc': 'Get the Node data for a given name for the Node.',
         'type': {'type': 'function', '_funcname': '_getNodeData',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'Name of the data to get.', },
                  ),
                  'returns': {'type': 'prim', 'desc': 'The stored node data.', }}},
        {'name': 'pop', 'desc': 'Pop (remove) a the Node data from the Node.',
         'type': {'type': 'function', '_funcname': '_popNodeData',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the data to remove from the node.', },
                  ),
                  'returns': {'type': 'prim', 'desc': 'The data removed.', }}},
        {'name': 'set', 'desc': 'Set the Node data for a given name on the Node.',
         'type': {'type': 'function', '_funcname': '_setNodeData',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the data.', },
                      {'name': 'valu', 'type': 'prim', 'desc': 'The data to store.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'list', 'desc': 'Get a list of the Node data on the Node as (name, value) tuples.',
         'type': {'type': 'function', '_funcname': '_listNodeData',
                  'returns': {'type': 'list', 'desc': 'List of (name, value) tuples stored on the node.', }}},
        {'name': 'load',
         'desc': 'Load the Node data onto the Node so that the Node data is packed and returned by the runtime.',
         'type': {'type': 'function', '_funcname': '_loadNodeData',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the data to load.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'cacheget',
         'desc': 'Retrieve data stored with cacheset() if it was stored more recently than the asof argument.',
         'type': {'type': 'function', '_funcname': 'cacheget',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the data to load.', },
                      {'name': 'asof', 'type': 'time', 'default': 'now', 'desc': 'The max cache age.'},
                  ),
                  'returns': {'type': 'prim', 'desc': 'The cached value or null.'}}},
        {'name': 'cacheset',
         'desc': 'Set a node data value with an envelope that tracks time for cache use.',
         'type': {'type': 'function', '_funcname': 'cacheset',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the data to set.', },
                      {'name': 'valu', 'type': 'prim', 'desc': 'The data to store.', },
                  ),
                  'returns': {'type': 'null', }}},
    )
    _storm_typename = 'node:data'
    _ismutable = True

    def __init__(self, node, path=None):

        Prim.__init__(self, node, path=path)
        self.locls.update(self.getObjLocals())

    def getObjLocals(self):
        return {
            'get': self._getNodeData,
            'set': self._setNodeData,
            'has': self._hasNodeData,
            'pop': self._popNodeData,
            'list': self._listNodeData,
            'load': self._loadNodeData,
            'cacheget': self.cacheget,
            'cacheset': self.cacheset,
        }

    @stormfunc(readonly=True)
    async def cacheget(self, name, asof='now'):
        envl = await self._getNodeData(name)
        if not envl:
            return None

        timetype = self.valu.view.core.model.type('time')

        asoftick = (await timetype.norm(asof))[0]
        if envl.get('asof') >= asoftick:
            return envl.get('data')

        return None

    async def cacheset(self, name, valu):
        envl = {'asof': s_common.now(), 'data': valu}
        return await self._setNodeData(name, envl)

    async def _storm_contains(self, item):
        item = await tostr(item)
        return await self.valu.hasData(item)

    @stormfunc(readonly=True)
    async def _hasNodeData(self, name):
        name = await tostr(name)
        return await self.valu.hasData(name)

    @stormfunc(readonly=True)
    async def _getNodeData(self, name):
        name = await tostr(name)
        return await self.valu.getData(name)

    async def _setNodeData(self, name, valu):
        name = await tostr(name)
        gateiden = self.valu.view.wlyr.iden
        confirm(('node', 'data', 'set', name), gateiden=gateiden)
        valu = await toprim(valu)
        s_json.reqjsonsafe(valu)
        return await self.valu.setData(name, valu)

    async def _popNodeData(self, name):
        name = await tostr(name)
        gateiden = self.valu.view.wlyr.iden
        confirm(('node', 'data', 'del', name), gateiden=gateiden)

        if self.path is not None:
            self.path.popData(self.valu.nid, name)

        return await self.valu.popData(name)

    @stormfunc(readonly=True)
    async def _listNodeData(self):
        return [x async for x in self.valu.iterData()]

    @stormfunc(readonly=True)
    async def _loadNodeData(self, name):
        name = await tostr(name)
        valu = await self.valu.getData(name)

        if self.path is not None:
            # set the data value into the path nodedata dict so it gets sent
            self.path.setData(self.valu.nid, name, valu)

# comparison operators mapped to the equivalent operator with the operands
# flipped (e.g. a > b -> b < a), used to dispatch a comparison on the
# right-hand operand's type.
_FlipCmpr = {
    '=': '=',
    '!=': '!=',
    '>': '<',
    '<': '>',
    '>=': '<=',
    '<=': '>=',
}

@registry.registerType
class Valu(Prim):
    '''
    A generic type and value tuple representing a typed Storm value.

    The first element of the tuple is a data model type name and the second is
    the normalized value. All type-driven behavior (comparison, deref, repr) is
    dispatched through the model Type resolved from that type name.
    '''
    _storm_locals = (
        {'name': 'type', 'desc': 'Get the type of the tuple.',
         'type': 'str'},
        {'name': 'is', 'desc': 'Check if the type in the tuple is a given type.',
         'type': {'type': 'function', '_funcname': '_methIsType',
                  'args': (
                      {'name': 'name', 'type': ['str', 'list'], 'desc': 'The type or types to compare the type in the tuple against.'},
                  ),
                  'returns': {'desc': 'True if the type is at least one of the types specified, false otherwise.',
                              'type': 'boolean'}}},

    )
    _storm_typename = 'valu'
    _ismutable = False

    def __init__(self, valu, path=None):
        valu, virts = valu
        Prim.__init__(self, valu, path=path)
        self.locls.update(self.getObjLocals())

        self.virts = virts

    def __hash__(self):
        return hash(self.valu[1])

    def __int__(self):
        valu = self.valu[1]
        if isinstance(valu, str):
            return int(valu, 0)
        return int(valu)

    def __index__(self):
        return self.__int__()

    def __float__(self):
        return float(self.valu[1])

    def __str__(self):
        return str(self.valu[1])

    def __len__(self):
        return len(self.valu[1])

    def __bool__(self):
        return bool(self.valu[1])

    def __eq__(self, othr):
        if isinstance(othr, Valu):
            return othr.valu[1] == self.valu[1]
        return othr == self.valu[1]

    def __lt__(self, othr):
        if isinstance(othr, Valu):
            return self.valu[1] < othr.valu[1]
        return self.valu[1] < othr

    def getObjLocals(self):
        return {
            'type': self.valu[0],
            'is': self._methIsType,
        }

    async def stormrepr(self):
        runt = s_scope.get('runt')
        tobj = runt.model.reqType(self.valu[0])
        valu = tobj.repr(self.valu[1])
        if not isinstance(valu, str):
            valu = str(valu)
        return valu

    async def _storm_copy(self):
        return self

    async def _storm_oper(self, oper, other, reverse=False):
        # When reverse is True this type is the right-hand operand: the comparison
        # is dispatched via the flipped operator (a > b -> b < a) and the expression
        # via the reverse expression funcs, so the operands are evaluated in written
        # order rather than swapped.

        runt = s_scope.get('runt')
        tobj = runt.model.reqType(self.valu[0])

        cmproper = _FlipCmpr.get(oper) if reverse else oper

        if cmproper is not None and (ctor := tobj.getCmprCtor(cmproper)) is not None:
            oval = other.valu[1] if isinstance(other, Valu) else other

            try:
                cmpr = await ctor(oval)
            except s_exc.BadTypeValu:
                return cmproper == '!='

            return await cmpr(self.valu[1])

        if isinstance(other, Valu):
            othername, otherval = other.valu[0], other.valu[1]
        else:
            ovalu = toValu(other)
            if not isinstance(ovalu, Valu):
                return None
            othername, otherval = ovalu.valu[0], ovalu.valu[1]

        ctor = None
        for name in runt.model.reqType(othername).types:
            if (ctor := tobj.getExprFunc(oper, name, reverse=reverse)) is not None:
                break

        if ctor is None:
            return None

        rtypename, rvalu = await ctor(self.valu[1], otherval)

        rtype = runt.model.reqType(rtypename)
        try:
            norm, info = await rtype.norm(rvalu)
        except s_exc.BadTypeValu as e:
            mesg = f'Invalid result for "{oper}" on {self.valu[0]} and {othername}: {e.get("mesg")}'
            raise s_exc.StormRuntimeError(mesg=mesg) from e

        return rtype.tostorm(norm, virts=info.get('virts'))

    def value(self):
        return self.valu[1]

    async def iter(self):
        try:
            items = tuple(self.valu[1])
        except TypeError as e:
            mesg = f'Value is not iterable: {s_common.trimText(repr(self.valu[1]))}'
            raise s_exc.StormRuntimeError(mesg=mesg) from e

        for item in items:
            yield item

    @stormfunc(readonly=True)
    async def _derefGet(self, name):
        name = await tostr(name)

        if self.virts is not None:
            if (valu := self.virts.get(name)) is not None:
                return valu[0]

        runt = s_scope.get('runt')
        if (tobj := runt.model.type(self.valu[0])) is not None:
            if name in tobj.virts:
                getr = tobj.getVirtGetr(name)
                return getr((self.valu[1], None, self.virts))

        return await fromprim(self.valu[1]).deref(name)

    @stormfunc(readonly=True)
    async def _methIsType(self, name):
        names = await toprim(name)

        if not isinstance(names, (list, tuple)):
            names = (name,)

        runt = s_scope.get('runt')

        if (tobj := runt.model.type(self.valu[0])) is not None:
            for name in names:
                if name in tobj.types:
                    return True

        return False

@registry.registerType
class NodeRef(Valu):
    '''
    A type and value tuple representing a node.

    This is the form-valued specialization of Valu.
    '''
    _storm_typename = 'noderef'
    exists = None

@registry.registerType
class Node(Prim):
    '''
    Implements the Storm api for a node instance.
    '''
    _storm_locals = (
        {'name': 'nid', 'desc': 'Get the node id of the Node.',
         'type': {'type': 'gtor', '_gtorfunc': '_gtorNodeNid',
                  'returns': {'type': ['int', 'null'], 'desc': 'The integer node id, or null if the node has no nid.', }}},
        {'name': 'form', 'desc': 'Get the form of the Node.',
         'type': {'type': 'gtor', '_gtorfunc': '_gtorNodeForm',
                  'returns': {'type': 'str', 'desc': 'The form of the Node.', }}},
        {'name': 'ndef', 'desc': 'Get the form and primary property of the Node.',
         'type': {'type': 'gtor', '_gtorfunc': '_gtorNodeNdef',
                  'returns': {'type': 'list', 'desc': 'A tuple of the form and primary property.', }}},
        {'name': 'pack', 'desc': '''
            Return the serializable/packed version of the Node.

            The packed node carries the virtual property values of the node, which a
            feed replays to rebuild them.
            ''',
         'type': {'type': 'function', '_funcname': '_methNodePack',
                  'args': (
                      {'name': 'dorepr', 'type': 'boolean', 'default': False,
                       'desc': 'Include repr information for human readable versions of properties.', },
                  ),
                  'returns': {'type': 'list', 'desc': 'A tuple containing the ndef and property bag of the node.', }}},
        {'name': 'repr', 'desc': 'Get the repr for the primary property or secondary property of a Node.',
         'type': {'type': 'function', '_funcname': '_methNodeRepr',
                  'args': (
                      {'name': 'name', 'type': 'str',
                       'desc': 'The name of the secondary property to get the repr for.', 'default': None, },
                      {'name': 'defv', 'type': 'str',
                       'desc': 'The default value to return if the secondary property does not exist',
                       'default': None, },
                  ),
                  'returns': {'type': 'str', 'desc': 'The string representation of the requested value.', }}},
        {'name': 'tags', 'desc': '''
         Get a list of the tags on the Node.

         Notes:
            When providing a glob argument, the following rules are used. A single asterisk(*) will replace exactly
            one dot-delimited component of a tag. A double asterisk(**) will replace one or more of any character.
         ''',
         'type': {'type': 'function', '_funcname': '_methNodeTags',
                  'args': (
                      {'name': 'glob', 'type': 'str', 'default': None,
                       'desc': 'A tag glob expression. If this is provided, only tags which match the expression '
                               'are returned.'},
                      {'name': 'leaf', 'type': 'boolean', 'default': False,
                       'desc': 'If true, only leaf tags are included in the returned tags.'},
                  ),
                  'returns': {'type': 'list',
                              'desc': 'A list of tags on the node. '
                              'If a glob match is provided, only matching tags are returned.', }}},
        {'name': 'edges', 'desc': 'Yields the (verb, nid) tuples for this nodes edges.',
         'type': {'type': 'function', '_funcname': '_methNodeEdges',
                  'args': (
                      {'name': 'verb', 'type': 'str', 'desc': 'If provided, only return edges with this verb.',
                       'default': None, },
                      {'name': 'reverse', 'type': 'boolean', 'desc': 'If true, yield edges with this node as the dest rather than source.',
                       'default': False, },
                  ),
                  'returns': {'name': 'Yields', 'type': 'list',
                              'desc': 'A tuple of (verb, nid) values for this nodes edges.', }}},
        {'name': 'addEdge', 'desc': 'Add a light-weight edge.',
         'type': {'type': 'function', '_funcname': '_methNodeAddEdge',
                  'args': (
                      {'name': 'verb', 'type': 'str', 'desc': 'The edge verb to add.'},
                      {'name': 'dest', 'type': ['int', 'str', 'bytes'], 'desc': 'The destination node id.'},
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'delEdge', 'desc': 'Remove a light-weight edge.',
         'type': {'type': 'function', '_funcname': '_methNodeDelEdge',
                  'args': (
                      {'name': 'verb', 'type': 'str', 'desc': 'The edge verb to remove.'},
                      {'name': 'dest', 'type': ['int', 'str', 'bytes'], 'desc': 'The destination node id to remove.'},
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'globtags', 'desc': 'Get a list of the tag components from a Node which match a tag glob expression.',
         'type': {'type': 'function', '_funcname': '_methNodeGlobTags',
                  'args': (
                      {'name': 'glob', 'type': 'str', 'desc': 'The glob expression to match.', },
                  ),
                  'returns':
                      {'type': 'list',
                       'desc': 'The components of tags which match the wildcard component of a glob expression.', }}},
        {'name': 'difftags', 'desc': 'Get and optionally apply the difference between the current set of tags and another set.',
         'type': {'type': 'function', '_funcname': '_methNodeDiffTags',
                  'args': (
                      {'name': 'tags', 'type': 'list', 'desc': 'The set to compare against.', },
                      {'name': 'prefix', 'type': 'str', 'default': None,
                       'desc': 'An optional prefix to match tags under.', },
                      {'name': 'apply', 'type': 'boolean', 'desc': 'If true, apply the diff.',
                       'default': False, },
                      {'name': 'norm', 'type': 'boolean', 'default': False,
                       'desc': 'Optionally norm the list of tags. If a prefix is provided, it will not be normed.'},
                  ),
                  'returns':
                      {'type': 'dict',
                       'desc': 'The tags which have been added/deleted in the new set.', }}},
        {'name': 'is', 'desc': 'Check if a Node is a given form or implements a given interface.',
         'type': {'type': 'function', '_funcname': '_methNodeIs',
                  'args': (
                      {'name': 'name', 'type': ['str', 'list'], 'desc': 'The form(s) or interface(s) to compare the Node against.'},
                  ),
                  'returns': {'desc': 'True if the node is at least one of the forms or implements at least one of the interfaces specified, false otherwise.',
                              'type': 'boolean'}}},

        {'name': 'value', 'desc': 'Get the value of the primary property of the Node.',
         'type': {'type': 'gtor', '_gtorfunc': '_gtorNodeValue',
                  'returns': {'type': 'prim', 'desc': 'The primary property.', }}},

        {'name': 'setValue', 'desc': 'Set the primary property value for a Node with special deconfliction rules.',
         'type': {'type': 'function', '_funcname': '_methNodeSetValue',
                  'args': (
                      {'name': 'valu', 'type': 'any', 'desc': 'The new value.'},
                  ),
                  'returns': {'type': 'null'}}},

        {'name': 'getByLayer', 'desc': 'Return a dict you can use to lookup which props/tags came from which layers.',
         'type': {'type': 'function', '_funcname': '_methGetByLayer',
                  'returns': {'type': 'dict', 'desc': 'property / tag lookup dictionary.', }}},

        {'name': 'getStorNodes',
         'desc': 'Return a list of "storage nodes" which were fused from the layers to make this node.',
         'type': {'type': 'function', '_funcname': '_methGetStorNodes',
                  'returns': {'type': 'list', 'desc': 'List of storage node objects.', }}},
    )
    _storm_typename = 'node'
    _ismutable = False

    def __init__(self, node, path=None):
        Prim.__init__(self, node, path=path)

        self.ctors['data'] = self._ctorNodeData
        self.ctors['props'] = self._ctorNodeProps

        self.gtors |= {
            'nid': self._gtorNodeNid,
            'form': self._gtorNodeForm,
            'ndef': self._gtorNodeNdef,
            'value': self._gtorNodeValue,
        }

        self.locls.update(self.getObjLocals())

    def __hash__(self):
        return hash((self._storm_typename, self.valu.nid))

    async def _storm_copy(self):
        return self

    def getObjLocals(self):
        return {
            'pack': self._methNodePack,
            'repr': self._methNodeRepr,
            'tags': self._methNodeTags,
            'edges': self._methNodeEdges,
            'addEdge': self._methNodeAddEdge,
            'delEdge': self._methNodeDelEdge,
            'globtags': self._methNodeGlobTags,
            'difftags': self._methNodeDiffTags,
            'is': self._methNodeIs,
            'setValue': self._methNodeSetValue,
            'getByLayer': self._methGetByLayer,
            'getStorNodes': self._methGetStorNodes,
        }

    @stormfunc(readonly=True)
    async def _methGetStorNodes(self):
        return await self.valu.getStorNodes()

    @stormfunc(readonly=True)
    def _methGetByLayer(self):
        return self.valu.getByLayer()

    def _ctorNodeData(self, path=None):
        return NodeData(self.valu, path=path)

    def _ctorNodeProps(self, path=None):
        return NodeProps(self.valu, path=path)

    @stormfunc(readonly=True)
    async def _methNodePack(self, dorepr=False):
        return self.valu.pack(dorepr=dorepr, virts=True)

    @stormfunc(readonly=True)
    async def _methNodeEdges(self, verb=None, reverse=False):
        verb = await toprim(verb)
        reverse = await tobool(reverse)

        if reverse:
            async for (verb, n1nid) in self.valu.iterEdgesN2(verb=verb):
                yield (verb, s_common.int64un(n1nid))
        else:
            async for (verb, n2nid) in self.valu.iterEdgesN1(verb=verb):
                yield (verb, s_common.int64un(n2nid))

    async def _methNodeAddEdge(self, verb, dest):
        verb = await tostr(verb)
        dest = await tonidbyts(dest)

        gateiden = self.valu.view.wlyr.iden
        confirm(('node', 'edge', 'add', verb), gateiden=gateiden)

        await self.valu.addEdge(verb, dest)

    async def _methNodeDelEdge(self, verb, dest):
        verb = await tostr(verb)
        dest = await tonidbyts(dest)

        gateiden = self.valu.view.wlyr.iden
        confirm(('node', 'edge', 'del', verb), gateiden=gateiden)

        await self.valu.delEdge(verb, dest)

    @stormfunc(readonly=True)
    async def _methNodeIs(self, name):
        names = await toprim(name)

        if not isinstance(names, (list, tuple)):
            names = (name,)

        for name in names:
            if name in self.valu.form.formtypes:
                return True

            if self.valu.form.implements(name):
                return True

        return False

    async def _methNodeSetValue(self, valu):
        valu = await tostor(valu)

        gateiden = self.valu.view.wlyr.iden
        confirm(('node', 'add', self.valu.form.name), gateiden=gateiden)

        await self.valu.setValue(valu)

    @stormfunc(readonly=True)
    async def _methNodeTags(self, glob=None, leaf=False):
        glob = await tostr(glob, noneok=True)
        leaf = await tobool(leaf)

        tags = self.valu.getTagNames()
        if leaf:
            _tags = []
            # brute force rather than build a tree.  faster in small sets.
            for tag in sorted((t for t in tags), reverse=True, key=lambda x: len(x)):
                look = tag + '.'
                if any([r.startswith(look) for r in _tags]):
                    continue
                _tags.append(tag)
            tags = _tags

        if glob is not None:
            regx = s_cache.getTagGlobRegx(glob)
            tags = [t for t in tags if regx.fullmatch(t)]
        return tags

    @stormfunc(readonly=True)
    async def _methNodeGlobTags(self, glob):
        glob = await tostr(glob)
        if glob.find('***') != -1:
            mesg = f'Tag globs may not be adjacent: {glob}'
            raise s_exc.BadArg(mesg=mesg)

        tags = self.valu.getTagNames()
        regx = s_cache.getTagGlobRegx(glob)
        ret = []
        for tag in tags:
            match = regx.fullmatch(tag)
            if match is not None:
                groups = match.groups()
                # Per discussion: The simple use case of a single match is
                # intuitive for a user to simply loop over as a raw list.
                # In contrast, a glob match which yields multiple matching
                # values would have to be unpacked.
                if len(groups) == 1:
                    ret.append(groups[0])
                else:
                    ret.append(groups)
        return ret

    async def _methNodeDiffTags(self, tags, prefix=None, apply=False, norm=False):
        norm = await tobool(norm)
        apply = await tobool(apply)

        if norm:
            normtags = set()
            tagpart = self.valu.view.core.model.type('syn:tag:part')

            async for part in toiter(tags):
                try:
                    normtags.add((await tagpart.norm(part))[0])
                except s_exc.BadTypeValu:
                    pass

            tags = normtags
        else:
            tags = set(await toprim(tags))

        if prefix:
            prefix = tuple((await tostr(prefix)).split('.'))
            plen = len(prefix)

            tags = set([prefix + tuple(tag.split('.')) for tag in tags if tag])
            curtags = set()
            for tag in self.valu.getTagNames():
                parts = tuple(tag.split('.'))
                if parts[:plen] == prefix:
                    curtags.add(parts)
        else:
            tags = set([tuple(tag.split('.')) for tag in tags if tag])
            curtags = set([tuple(tag.split('.')) for tag in self.valu.getTagNames()])

        adds = set([tag for tag in tags if tag not in curtags])
        dels = set()
        for cur in curtags:
            clen = len(cur)
            for tag in tags:
                if tag[:clen] == cur:
                    break
            else:
                dels.add(cur)

        adds = ['.'.join(tag) for tag in adds]
        dels = ['.'.join(tag) for tag in dels]
        if apply:
            # confirm every tag up front so a denial does not leave a partial apply
            gateiden = self.valu.view.wlyr.iden
            for tag in adds:
                confirm(('node', 'tag', 'add', *tag.split('.')), gateiden=gateiden)

            for tag in dels:
                confirm(('node', 'tag', 'del', *tag.split('.')), gateiden=gateiden)

            for tag in adds:
                await self.valu.addTag(tag)

            for tag in dels:
                await self.valu.delTag(tag)

        return {'adds': adds, 'dels': dels}

    async def _gtorNodeNid(self):
        return self.valu.intnid()

    async def _gtorNodeValue(self):
        return self.valu.ndef[1]

    async def _gtorNodeForm(self):
        return self.valu.ndef[0]

    async def _gtorNodeNdef(self):
        return self.valu.ndef

    @stormfunc(readonly=True)
    async def _methNodeRepr(self, name=None, defv=None):
        name = await toprim(name)
        defv = await toprim(defv)
        return self.valu.repr(name=name, defv=defv)

@registry.registerType
class PathMeta(Dict):
    '''
    Put the storm deref/setitem/iter convention on top of path meta information.
    '''
    _storm_typename = 'node:path:meta'
    _ismutable = True

    def __init__(self, path):
        Prim.__init__(self, None, path=path)

    def __len__(self):
        return len(self.path.metadata)

    async def _getData(self):
        return self.path.metadata

    async def deref(self, name):
        name = await tostr(name)
        return self.path.metadata.get(name)

    @stormfunc(readonly=True)
    async def setitem(self, name, valu):
        name = await tostr(name)
        if valu is undef:
            self.path.metadata.pop(name, None)
            return
        self.path.meta(name, valu)

    async def iter(self):
        # prevent "edit while iter" issues
        for item in list(self.path.metadata.items()):
            yield item

    async def stormrepr(self):
        # Avoid deep value reprs since path metadata can hold cyclic references.
        return f'{self._storm_typename}: {{...{len(self.path.metadata)} items}}'

@registry.registerType
class PathVars(Dict):
    '''
    Put the storm deref/setitem/iter convention on top of path variables.
    '''
    _storm_typename = 'node:path:vars'
    _ismutable = True

    def __init__(self, path):
        Prim.__init__(self, None, path=path)

    def __len__(self):
        return len(self.path.vars)

    async def _getData(self):
        return self.path.vars

    async def deref(self, name):
        name = await tostr(name)

        valu = self.path.getVar(name)
        if valu is not s_common.novalu:
            return valu

        mesg = f'No var with name: {name}.'
        raise s_exc.StormRuntimeError(mesg=mesg)

    @stormfunc(readonly=True)
    async def setitem(self, name, valu):
        name = await tostr(name)
        runt = s_scope.get('runt')

        if name in ('lib', 'node', 'path'):
            raise s_exc.StormRuntimeError(mesg=f'Assignment to reserved variable ${name} is not allowed.')

        if valu is undef:
            await self.path.popVar(name)
            if runt:
                await runt.popVar(name)
            return

        await self.path.setVar(name, valu)
        if runt:
            await runt.setVar(name, valu)

    async def iter(self):
        # prevent "edit while iter" issues
        for item in list(self.path.vars.items()):
            yield item

    async def stormrepr(self):
        # Avoid deep value reprs since path vars can hold cyclic references to self.
        return f'{self._storm_typename}: {{...{len(self.path.vars)} vars}}'

@registry.registerType
class Path(Prim):
    '''
    Implements the Storm API for the Path object.
    '''
    _storm_locals = (
        {'name': 'vars', 'desc': 'The PathVars object for the Path.', 'type': 'node:path:vars', },
        {'name': 'meta', 'desc': 'The PathMeta object for the Path.', 'type': 'node:path:meta', },
        {'name': 'links', 'desc': 'The list of links which this Path has been forked from during pivot operations.',
         'type': {'type': 'function', '_funcname': '_methPathLinks',
                  'returns': {'type': 'list', 'desc': 'A list of (node id, link info) tuples.', }}},
        {'name': 'listvars', 'desc': 'List variables available in the path of a storm query.',
         'type': {'type': 'function', '_funcname': '_methPathListVars',
                  'returns': {'type': 'list',
                              'desc': 'List of tuples containing the name and value of path variables.', }}},
    )
    _storm_typename = 'node:path'
    _ismutable = True

    def __init__(self, node, path=None):
        Prim.__init__(self, node, path=path)
        self.locls.update(self.getObjLocals())
        self.locls.update({
            'vars': PathVars(path),
            'meta': PathMeta(path),
        })

    def getObjLocals(self):
        return {
            'links': self._methPathLinks,
            'listvars': self._methPathListVars,
        }

    @stormfunc(readonly=True)
    async def _methPathLinks(self):
        return copy.deepcopy(self.valu.links)

    @stormfunc(readonly=True)
    async def _methPathListVars(self):
        return list(self.path.vars.items())

@registry.registerLib
class LibLayer(Lib):
    '''
    A Storm Library for interacting with Layers in the Cortex.
    '''
    _storm_lib_path = ('layer',)
    _storm_locals = (
        {'name': 'add', 'desc': 'Add a layer to the Cortex.',
         'type': {'type': 'function', '_funcname': '_libLayerAdd',
                  'args': (
                      {'name': 'ldef', 'type': 'dict', 'desc': 'The layer definition dictionary.', 'default': None, },
                  ),
                  'returns': {'type': 'layer',
                              'desc': 'A `layer` object representing the new layer.', }}},
        {'name': 'del', 'desc': 'Delete a layer from the Cortex.',
         'type': {'type': 'function', '_funcname': '_libLayerDel',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden of the layer to delete.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'get', 'desc': 'Get a Layer from the Cortex. Raises `NoSuchIden` if no '
                                'such layer exists or the user cannot read it.',
         'type': {'type': 'function', '_funcname': '_libLayerGet',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'default': None,
                       'desc': 'The iden of the layer to get. '
                               'If not set, this defaults to the top layer of the current View.', },
                  ),
                  'returns': {'type': 'layer', 'desc': 'The storm layer object.', }}},
        {'name': 'list', 'desc': 'List the layers in a Cortex.',
         'type': {'type': 'function', '_funcname': '_libLayerList',
                  'returns': {'type': 'list', 'desc': 'List of `layer` objects.', }}},
    )

    def getObjLocals(self):
        return {
            'add': self._libLayerAdd,
            'del': self._libLayerDel,
            'get': self._libLayerGet,
            'list': self._libLayerList,
        }

    async def _libLayerAdd(self, ldef=None):
        if ldef is None:
            ldef = {}
        else:
            ldef = await toprim(ldef)

        ldef['creator'] = self.runt.user.iden

        self.runt.confirm(('layer', 'add'))
        ldef = await self.runt.view.core.addLayer(ldef)

        return Layer(self.runt, ldef, path=self.path)

    async def _libLayerDel(self, iden):
        iden = await tostr(iden)
        ldef = await self.runt.view.core.getLayerDef(iden)
        if ldef is None:
            mesg = f'No layer with iden: {iden}'
            raise s_exc.NoSuchIden(mesg=mesg)

        layriden = ldef.get('iden')

        self.runt.confirm(('layer', 'del'), gateiden=iden)
        return await self.runt.view.core.delLayer(layriden)

    @stormfunc(readonly=True)
    async def _libLayerGet(self, iden=None):

        iden = await tostr(iden, noneok=True)
        explicit = iden is not None
        if iden is None:
            iden = self.runt.view.wlyr.iden

        ldef = await self.runt.view.core.getLayerDef(iden=iden)

        # a layer the user cannot read is hidden the same as a missing one, so we
        # do not leak the existence of layers outside their readable views.
        # $lib.layer.list() filters the same way: a layer is readable when the
        # user can read a view it belongs to, or is admin of its gate.
        if ldef is None or (explicit and not self.runt.userCanReadLayer(iden)):
            mesg = f'No layer with iden: {iden}'
            raise s_exc.NoSuchIden(mesg=mesg)

        return Layer(self.runt, ldef, path=self.path)

    @stormfunc(readonly=True)
    async def _libLayerList(self):
        defs = await self.runt.view.core.getLayerDefs()
        return [Layer(self.runt, ldef, path=self.path) for ldef in defs
                if self.runt.userCanReadLayer(ldef['iden'])]

@registry.registerType
class Layer(Prim):
    '''
    Implements the Storm api for a layer instance.
    '''
    _storm_locals = (
        {'name': 'iden', 'desc': 'The iden of the Layer.', 'type': 'str'},
        {'name': 'name', 'desc': 'The name of the Layer.', 'type': 'str'},
        {'name': 'set', 'desc': 'Set an arbitrary value in the Layer definition.',
         'type': {'type': 'function', '_funcname': '_methLayerSet',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name to set.', },
                      {'name': 'valu', 'type': 'any', 'desc': 'The value to set.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'get', 'desc': 'Get a arbitrary value in the Layer definition.',
         'type': {'type': 'function', '_funcname': '_methLayerGet',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'Name of the value to get.', },
                      {'name': 'defv', 'type': 'prim', 'default': None,
                       'desc': 'The default value returned if the name is not set in the Layer.', },
                  ),
                  'returns': {'type': 'prim', 'desc': 'The value requested or the default value.', }}},
        {'name': 'repr', 'desc': 'Get a string representation of the Layer.',
         'type': {'type': 'function', '_funcname': '_methLayerRepr',
                  'returns': {'type': 'str', 'desc': 'A string that can be printed, representing a Layer.', }}},
        {'name': 'edited', 'desc': 'Return the last time the layer was edited or null if no edits are present.',
         'type': {'type': 'function', '_funcname': '_methLayerEdited',
                  'returns': {'type': 'time', 'desc': 'The last time the layer was edited.', }}},
        {'name': 'addPush', 'desc': 'Configure the layer to push edits to a remote layer/feed.',
         'type': {'type': 'function', '_funcname': '_addPush',
                  'args': (
                      {'name': 'url', 'type': 'str', 'desc': 'A telepath URL of the target layer/feed.', },
                      {'name': 'offs', 'type': 'int', 'desc': 'The local layer offset to begin pushing from',
                       'default': 0, },
                      {'name': 'queue_size', 'type': 'int', 'desc': 'The queue size of the pusher.',
                       'default': s_const.layer_pdef_qsize},
                      {'name': 'chunk_size', 'type': 'int',
                       'desc': 'The chunk size of the pusher when pushing edits.',
                       'default': s_const.layer_pdef_csize}
                  ),
                  'returns': {'type': 'dict', 'desc': 'Dictionary containing the push definition.', }}},
        {'name': 'delPush', 'desc': 'Remove a push config from the layer.',
         'type': {'type': 'function', '_funcname': '_delPush',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden of the push config to remove.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'addPull', 'desc': 'Configure the layer to pull edits from a remote layer/feed.',
         'type': {'type': 'function', '_funcname': '_addPull',
                  'args': (
                      {'name': 'url', 'type': 'str', 'desc': 'The telepath URL to a layer/feed.', },
                      {'name': 'offs', 'type': 'int', 'desc': 'The offset to begin from.', 'default': 0, },
                      {'name': 'queue_size', 'type': 'int', 'desc': 'The queue size of the puller.',
                       'default': s_const.layer_pdef_qsize},
                      {'name': 'chunk_size', 'type': 'int',
                       'desc': 'The chunk size of the puller when consuming edits.',
                       'default': s_const.layer_pdef_csize}
                  ),
                  'returns': {'type': 'dict', 'desc': 'Dictionary containing the pull definition.', }}},
        {'name': 'pushs', 'desc': '''
            The push configurations of the layer.

            Examples:
                Disable every push configuration of the layer::

                    for ($iden, $push) in $layer.pushs {
                        $push.enabled = (false)
                    }

                Enable a push configuration of the layer::

                    $layer.pushs.$pushiden.enabled = (true)
            ''',
         'type': {'type': 'gtor', '_gtorfunc': '_gtorPushs',
                  'returns': {'type': 'layer:pushs', 'desc': 'The push configurations of the layer.', }}},
        {'name': 'pulls', 'desc': '''
            The pull configurations of the layer.

            Examples:
                Disable every pull configuration of the layer::

                    for ($iden, $pull) in $layer.pulls {
                        $pull.enabled = (false)
                    }

                Enable a pull configuration of the layer::

                    $layer.pulls.$pulliden.enabled = (true)
            ''',
         'type': {'type': 'gtor', '_gtorfunc': '_gtorPulls',
                  'returns': {'type': 'layer:pulls', 'desc': 'The pull configurations of the layer.', }}},
        {'name': 'delPull', 'desc': 'Remove a pull config from the layer.',
         'type': {'type': 'function', '_funcname': '_delPull',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden of the push config to remove.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'getTagCount', 'desc': '''
            Return the number of tag rows in the layer for the given tag and optional form.

            Examples:
                Get the number of `inet:ip` nodes with the `$foo.bar` tag::

                    $count = $lib.layer.get().getTagCount(foo.bar, formname=inet:ip)''',
         'type': {'type': 'function', '_funcname': '_methGetTagCount',
                  'args': (
                      {'name': 'tagname', 'type': 'str', 'desc': 'The name of the tag to look up.', },
                      {'name': 'formname', 'type': 'str', 'desc': 'The form to constrain the look up by.',
                       'default': None, },
                  ),
                  'returns': {'type': 'int', 'desc': 'The count of tag rows.', }}},
        {'name': 'getPropCount',
         'desc': 'Get the number of property rows in the layer for the given full form or property name.',
         'type': {'type': 'function', '_funcname': '_methGetPropCount',
                  'args': (
                      {'name': 'propname', 'type': 'str', 'desc': 'The property or form name to look up.', },
                      {'name': 'valu', 'type': 'any', 'default': '$lib.undef',
                       'desc': 'A specific value of the property to look up.', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The count of rows.', }}},
        {'name': 'getPropArrayCount',
         'desc': 'Get the number of individual value rows in the layer for the given array property name.',
         'type': {'type': 'function', '_funcname': '_methGetPropArrayCount',
                  'args': (
                      {'name': 'propname', 'type': 'str', 'desc': 'The property name to look up.', },
                      {'name': 'valu', 'type': 'any', 'default': '$lib.undef',
                       'desc': 'A specific value in the array property to look up.', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The count of rows.', }}},
        {'name': 'getTagPropCount',
         'desc': 'Get the number of rows in the layer for the given tag property.',
         'type': {'type': 'function', '_funcname': '_methGetTagPropCount',
                  'args': (
                      {'name': 'tag', 'type': 'str', 'desc': 'The tag to look up.', },
                      {'name': 'propname', 'type': 'str', 'desc': 'The property name to look up.', },
                      {'name': 'form', 'type': 'str', 'default': None,
                       'desc': 'The optional form to look up.', },
                      {'name': 'valu', 'type': 'any', 'default': '$lib.undef',
                       'desc': 'A specific value of the property to look up.', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The count of rows.', }}},
        {'name': 'getFormCounts', 'desc': '''
            Get the formcounts for the Layer.

            Example:
                Get the formcounts for the current Layer::

                    $counts = $lib.layer.get().getFormCounts()''',
         'type': {'type': 'function', '_funcname': '_methGetFormcount',
                  'returns': {'type': 'dict',
                              'desc': 'Dictionary containing form names and the count of the nodes in the Layer.', }}},
        {'name': 'getPropValues',
         'desc': 'Yield unique property values in the layer for the given form or property name.',
         'type': {'type': 'function', '_funcname': '_methGetPropValues',
                  'args': (
                      {'name': 'propname', 'type': 'str', 'desc': 'The property or form name to look up.', },
                  ),
                  'returns': {'name': 'yields', 'type': 'any', 'desc': 'Unique property values.', }}},
        {'name': 'getStorNodes', 'desc': '''
            Get nid, sode tuples representing the data stored in the layer.

            Notes:
                The storage nodes represent **only** the data stored in the layer
                and may not represent whole nodes.
            ''',
         'type': {'type': 'function', '_funcname': 'getStorNodes',
                  'returns': {'name': 'Yields', 'type': 'list', 'desc': 'Tuple of nid, sode values.', }}},
        {'name': 'getStorNodesByForm', 'desc': '''
            Get nid, sode tuples representing the data stored in the layer for a given form.

            Notes:
                The storage nodes represent **only** the data stored in the layer
                and may not represent whole nodes.
            ''',
         'type': {'type': 'function', '_funcname': 'getStorNodesByForm',
                  'args': (
                      {'name': 'form', 'type': 'str',
                       'desc': 'The name of the form to get storage nodes for.'},
                   ),
                  'returns': {'name': 'Yields', 'type': 'list', 'desc': 'Tuple of nid, sode values.', }}},
        {'name': 'getStorNodesByProp', 'desc': '''
            Get nid, sode tuples representing the data stored in the layer for a given property.

            Notes:

                The storage nodes represent **only** the data stored in the layer
                and may not represent whole nodes.
            ''',
         'type': {'type': 'function', '_funcname': 'getStorNodesByProp',
                  'args': (
                      {'name': 'propname', 'type': 'str', 'desc': 'The full property name to lift by.'},
                      {'name': 'propvalu', 'type': 'prim', 'desc': 'The value for the property.', 'default': None},
                      {'name': 'propcmpr', 'type': 'str', 'desc': 'The comparison operation to use on the value.',
                       'default': '='},
                  ),
                  'returns': {'name': 'Yields', 'type': 'list', 'desc': 'Tuple of nid, sode values.', }}},
        {'name': 'setStorNodeProp',
         'desc': 'Set a property on a node in this layer.',
         'type': {'type': 'function', '_funcname': 'setStorNodeProp',
                  'args': (
                      {'name': 'nid', 'type': ['int', 'str', 'bytes'], 'desc': 'The node id.'},
                      {'name': 'prop', 'type': 'str', 'desc': 'The property name to set.'},
                      {'name': 'valu', 'type': 'any', 'desc': 'The value to set.'},
                  ),
                  'returns': {'type': 'boolean', 'desc': 'Returns true if edits were made.'}}},
        {'name': 'delStorNode',
         'desc': 'Delete a storage node, node data, and associated edges from a node in this layer.',
         'type': {'type': 'function', '_funcname': 'delStorNode',
                  'args': (
                      {'name': 'nid', 'type': ['int', 'str', 'bytes'], 'desc': 'The node id.'},
                  ),
                  'returns': {'type': 'boolean', 'desc': 'Returns true if edits were made.'}}},
        {'name': 'delStorNodeProp',
         'desc': 'Delete a property from a node in this layer.',
         'type': {'type': 'function', '_funcname': 'delStorNodeProp',
                  'args': (
                      {'name': 'nid', 'type': ['int', 'str', 'bytes'], 'desc': 'The node id.'},
                      {'name': 'prop', 'type': 'str', 'desc': 'The property name to delete.'},
                  ),
                  'returns': {'type': 'boolean', 'desc': 'Returns true if edits were made.'}}},
        {'name': 'delNodeData',
         'desc': 'Delete node data from a node in this layer.',
         'type': {'type': 'function', '_funcname': 'delNodeData',
                  'args': (
                      {'name': 'nid', 'type': ['int', 'str', 'bytes'], 'desc': 'The node id.'},
                      {'name': 'name', 'type': 'str', 'default': None, 'desc': 'The node data key to delete.'},
                  ),
                  'returns': {'type': 'boolean', 'desc': 'Returns true if edits were made.'}}},
        {'name': 'delEdge',
         'desc': 'Delete edges from a node in this layer.',
         'type': {'type': 'function', '_funcname': 'delEdge',
                  'args': (
                      {'name': 'n1nid', 'type': ['int', 'str', 'bytes'], 'desc': 'The N1 node id.'},
                      {'name': 'verb', 'type': 'str', 'desc': 'The edge verb to delete.'},
                      {'name': 'n2nid', 'type': ['int', 'str', 'bytes'], 'desc': 'The N2 node id.'},
                  ),
                  'returns': {'type': 'boolean', 'desc': 'Returns true if edits were made.'}}},
        {'name': 'verify', 'desc': '''
            Verify consistency between the node storage and indexes in the given layer.

            Example:
                Get all messages about consistency issues in the default layer::

                    for $mesg in $lib.layer.get().verify() {
                        $lib.print($mesg)
                    }

            Notes:
                The config format argument and message format yielded by this API is considered BETA
                and may be subject to change! The formats will be documented when the convention stabilizes.
            ''',
         'type': {'type': 'function', '_funcname': 'verify',
                  'args': (
                      {'name': 'config', 'type': 'dict', 'desc': 'The scan config to use (default all enabled).', 'default': None},
                  ),
                  'returns': {'name': 'Yields', 'type': 'list',
                              'desc': 'Yields messages describing any index inconsistencies.', }}},
        {'name': 'getStorNode', 'desc': '''
            Retrieve the raw storage node for the specified node id.
            ''',
         'type': {'type': 'function', '_funcname': 'getStorNode',
                  'args': (
                      {'name': 'nid', 'type': ['int', 'str', 'bytes'], 'desc': 'The node id of the node.'},
                  ),
                  'returns': {'type': 'dict', 'desc': 'The storage node dictionary.', }}},
        {'name': 'liftByProp', 'desc': '''
            Lift and yield nodes with the property and optional value set within the layer.

            Example:
                Yield all nodes with the property `ou:org:name` set in the top layer::

                    yield $lib.layer.get().liftByProp(ou:org:name)

                Yield all nodes with the property `ou:org:name=woot` in the top layer::

                    yield $lib.layer.get().liftByProp(ou:org:name, woot)

                Yield all nodes with the property `ou:org:name^=woot` in the top layer::

                    yield $lib.layer.get().liftByProp(ou:org:name, woot, "^=")

            ''',
         'type': {'type': 'function', '_funcname': 'liftByProp',
                  'args': (
                      {'name': 'propname', 'type': 'str', 'desc': 'The full property name to lift by.'},
                      {'name': 'propvalu', 'type': 'any', 'desc': 'The value for the property.', 'default': None},
                      {'name': 'propcmpr', 'type': 'str', 'desc': 'The comparison operation to use on the value.', 'default': '='},
                  ),
                  'returns': {'name': 'Yields', 'type': 'node',
                              'desc': 'Yields nodes.', }}},
        {'name': 'liftByTag', 'desc': '''
            Lift and yield nodes with the tag set within the layer.

            Example:
                Yield all nodes with the tag #foo set in the layer::

                    yield $lib.layer.get().liftByTag(foo)

                Yield all inet:fqdn with the tag #foo set in the layer::

                    yield $lib.layer.get().liftByTag(foo, inet:fqdn)

            ''',
         'type': {'type': 'function', '_funcname': 'liftByTag',
                  'args': (
                      {'name': 'tagname', 'type': 'str', 'desc': 'The tag name to lift by.'},
                      {'name': 'formname', 'type': 'str', 'desc': 'The optional form to lift.', 'default': None},
                  ),
                  'returns': {'name': 'Yields', 'type': 'node',
                              'desc': 'Yields nodes.', }}},

        {'name': 'liftByNodeData', 'desc': '''
            Lift and yield nodes with the given node data key set within the layer.

            Example:
                Yield all nodes with the data key zootsuit set in the top layer::

                    yield $lib.layer.get().liftByNodeData(zootsuit)

            ''',
         'type': {'type': 'function', '_funcname': 'liftByNodeData',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The node data name to lift by.'},
                  ),
                  'returns': {'name': 'Yields', 'type': 'node',
                              'desc': 'Yields nodes.', }}},

        {'name': 'hasEdge', 'desc': 'Check if a light edge between two nodes exists in the layer.',
         'type': {'type': 'function', '_funcname': 'hasEdge',
                  'args': (
                      {'name': 'n1nid', 'type': ['int', 'str', 'bytes'], 'desc': 'The N1 node id.'},
                      {'name': 'verb', 'type': 'str', 'desc': 'The edge verb.'},
                      {'name': 'n2nid', 'type': ['int', 'str', 'bytes'], 'desc': 'The N2 node id.'},
                  ),
                  'returns': {'type': 'boolean',
                              'desc': 'True if the edge exists in the layer, False if it is a tombstone, or None if not present.'}}},

        {'name': 'getEdges', 'desc': '''
            Yield (n1nid, verb, n2nid, istombstone) tuples for any light edges in the layer.

            Example:
                Iterate the light edges in `$layer`::

                    for ($n1nid, $verb, $n2nid, $tomb) in $layer.getEdges() {
                        if $tomb {
                            $lib.print(`{$n1nid} -({$verb})> {$n2nid}`)
                        } else {
                            $lib.print(`{$n1nid} +({$verb})> {$n2nid}`)
                        }
                    }

            ''',
         'type': {'type': 'function', '_funcname': 'getEdges',
                  'args': (),
                  'returns': {'name': 'Yields', 'type': 'list',
                              'desc': 'Yields (<n1nid>, <verb>, <n2nid>) tuples', }}},

        {'name': 'getEdgesByN1', 'desc': '''
            Yield (verb, n2nid, istombstone) tuples for any light edges in the layer for the source node id.

            Example:
                Iterate the N1 edges for `$node`::

                    for ($verb, $n2nid, $tomb) in $layer.getEdgesByN1($node) {
                        if $tomb {
                            $lib.print(`-({$verb})> {$n2nid}`)
                        } else {
                            $lib.print(`+({$verb})> {$n2nid}`)
                        }
                    }

            ''',
         'type': {'type': 'function', '_funcname': 'getEdgesByN1',
                  'args': (
                      {'name': 'nid', 'type': ['int', 'str', 'bytes'], 'desc': 'The node id of the node.'},
                      {'name': 'verb', 'type': 'str', 'desc': 'An optional edge verb to filter by.', 'default': None},
                  ),
                  'returns': {'name': 'Yields', 'type': 'list',
                              'desc': 'Yields (<verb>, <n2nid>, <istombstone>) tuples', }}},

        {'name': 'getEdgesByN2', 'desc': '''
            Yield (verb, n1nid, istombstone) tuples for any light edges in the layer for the target node id.

            Example:
                Iterate the N2 edges for `$node`::

                    for ($verb, $n1nid) in $layer.getEdgesByN2($node) {
                        if $tomb {
                            $lib.print(`-({$verb})> {$n1nid}`)
                        } else {
                            $lib.print(`+({$verb})> {$n1nid}`)
                        }
                    }
            ''',
         'type': {'type': 'function', '_funcname': 'getEdgesByN2',
                  'args': (
                      {'name': 'nid', 'type': ['int', 'str', 'bytes'], 'desc': 'The node id of the node.'},
                      {'name': 'verb', 'type': 'str', 'desc': 'An optional edge verb to filter by.', 'default': None},
                  ),
                  'returns': {'name': 'Yields', 'type': 'list',
                              'desc': 'Yields (<verb>, <n1nid>, <istombstone>) tuples', }}},
        {'name': 'getTombstones', 'desc': '''
            Get (nid, tombtype, info) tuples representing tombstones stored in the layer.
            ''',
         'type': {'type': 'function', '_funcname': 'getTombstones',
                  'returns': {'name': 'Yields', 'type': 'list',
                              'desc': 'Tuple of node id, tombstone type, and type specific info.'}}},
        {'name': 'getEdgeTombstones', 'desc': '''
            Get (n1nid, verb, n2nid) tuples representing edge tombstones stored in the layer.
            ''',
         'type': {'type': 'function', '_funcname': 'getEdgeTombstones',
                  'args': (
                      {'name': 'verb', 'type': 'str', 'default': None,
                       'desc': 'The optional verb to lift edge tombstones for.'},
                  ),
                  'returns': {'name': 'Yields', 'type': 'list', 'desc': 'Tuple of n1nid, verb, n2nid.'}}},
        {'name': 'delTombstone', 'desc': '''
            Delete a tombstone stored in the layer.

            May only be called on the write layer of the current view. Removing a
            tombstone makes the value it masks visible again, so it requires the "add"
            permission for that value (`node.add`, `node.prop.set`, `node.tag.add`,
            `node.data.set`, or `node.edge.add`) rather than the "del" permission.

            Deleting a tag or tagprop tombstone also deletes the tombstones on the tags
            above it, since a node may not carry a tag without the tags above it.
            ''',
         'type': {'type': 'function', '_funcname': 'delTombstone',
                  'args': (
                      {'name': 'nid', 'type': ['int', 'str', 'bytes'], 'desc': 'The node id of the node.'},
                      {'name': 'tombtype', 'type': 'int', 'desc': 'The tombstone type.'},
                      {'name': 'tombinfo', 'type': 'list', 'desc': 'The tombstone info to delete.'},
                  ),
                  'returns': {'type': 'boolean',
                              'desc': 'True if the tombstone was deleted, False if not.'}}},
        {'name': 'getNodeData', 'desc': '''
            Yield (name, valu, istombstone) tuples for any node data in the layer for the target node nid.

            Example:
                Iterate the node data for `$node`::

                    for ($name, $valu, $tomb) in $layer.getNodeData($node.nid) {
                        if $tomb {
                            $lib.print(`{$name} DELETED`)
                        } else {
                            $lib.print(`{$name} = {$valu}`)
                        }
                    }
            ''',
         'type': {'type': 'function', '_funcname': 'getNodeData',
                  'args': (
                      {'name': 'nid', 'type': ['int', 'str', 'bytes'], 'desc': 'The node id of the node.'},
                  ),
                  'returns': {'name': 'Yields', 'type': 'list',
                              'desc': 'Yields (<name>, <valu>, <istombstone>>) tuples', }}},
    )
    _storm_typename = 'layer'
    _ismutable = False

    def __init__(self, runt, ldef, path=None):
        Prim.__init__(self, ldef, path=path)
        self.runt = runt

        # hide any passwd in push URLs
        pushs = ldef.get('pushs')
        if pushs is not None:
            for pdef in pushs.values():
                url = pdef.get('url')
                if url is not None:
                    pdef['url'] = s_urlhelp.sanitizeUrl(url)

        pulls = ldef.get('pulls')
        if pulls is not None:
            for pdef in pulls.values():
                url = pdef.get('url')
                if url is not None:
                    pdef['url'] = s_urlhelp.sanitizeUrl(url)

        self.locls.update(self.getObjLocals())
        self.locls['iden'] = self.valu.get('iden')
        self.locls['name'] = self.valu.get('name')

        self.gtors.update({
            'pushs': self._gtorPushs,
            'pulls': self._gtorPulls,
        })

    def __hash__(self):
        return hash((self._storm_typename, self.locls['iden']))

    def getObjLocals(self):
        return {
            'set': self._methLayerSet,
            'get': self._methLayerGet,
            'repr': self._methLayerRepr,
            'edited': self._methLayerEdited,
            'verify': self.verify,
            'addPush': self._addPush,
            'delPush': self._delPush,
            'addPull': self._addPull,
            'delPull': self._delPull,
            'hasEdge': self.hasEdge,
            'getEdges': self.getEdges,
            'liftByTag': self.liftByTag,
            'liftByProp': self.liftByProp,
            'liftByNodeData': self.liftByNodeData,
            'getTagCount': self._methGetTagCount,
            'getPropCount': self._methGetPropCount,
            'getPropValues': self._methGetPropValues,
            'getTagPropCount': self._methGetTagPropCount,
            'getPropArrayCount': self._methGetPropArrayCount,
            'getFormCounts': self._methGetFormcount,
            'getStorNode': self.getStorNode,
            'getStorNodes': self.getStorNodes,
            'getStorNodesByForm': self.getStorNodesByForm,
            'getStorNodesByProp': self.getStorNodesByProp,
            'getEdgesByN1': self.getEdgesByN1,
            'getEdgesByN2': self.getEdgesByN2,
            'delTombstone': self.delTombstone,
            'getTombstones': self.getTombstones,
            'getEdgeTombstones': self.getEdgeTombstones,
            'getNodeData': self.getNodeData,
            'setStorNodeProp': self.setStorNodeProp,
            'delStorNode': self.delStorNode,
            'delStorNodeProp': self.delStorNodeProp,
            'delNodeData': self.delNodeData,
            'delEdge': self.delEdge,
        }

    @stormfunc(readonly=True)
    async def liftByTag(self, tagname, formname=None):
        tagname = await tostr(tagname)
        formname = await tostr(formname, noneok=True)

        if formname is not None and self.runt.view.core.model.form(formname) is None:
            raise s_exc.NoSuchForm.init(formname)

        iden = self.valu.get('iden')
        layr = self.runt.view.core.getLayer(iden)

        await self.runt.reqUserCanReadLayer(iden)
        async for _, nid, _ in layr.liftByTag(tagname, form=formname):
            yield await self.runt.view._joinStorNode(nid)

    async def _liftByProp(self, propname, propvalu=None, propcmpr='='):

        propname = await tostr(propname)
        propvalu = await tostor(propvalu)
        propcmpr = await tostr(propcmpr)

        iden = self.valu.get('iden')
        layr = self.runt.view.core.getLayer(iden)

        await self.runt.reqUserCanReadLayer(iden)

        if propname[0] == '.':
            name = propname[1:]
            ptyp = self.runt.view.core.model.reqMetaType(name)

            if propvalu is None:
                async for _, nid, sref in layr.liftByMeta(name):
                    yield nid, sref
                return

            norm, info = await ptyp.norm(propvalu, opts={'view': False})
            cmprvals = await ptyp.getStorCmprs(propcmpr, norm)
            async for _, nid, sref in layr.liftByMetaValu(name, cmprvals):
                yield nid, sref

        else:
            prop = self.runt.view.core.model.reqProp(propname)

            if prop.isform:
                liftform = prop.name
                liftprop = None
            else:
                liftform = prop.form.name
                liftprop = prop.name

            if propvalu is None:
                async for _, nid, sref in layr.liftByProp(liftform, liftprop):
                    yield nid, sref
                return

            norm, info = await prop.type.norm(propvalu, opts={'view': False})
            if prop.type.ispoly:
                norm = norm[1]

            cmprvals = await prop.type.getStorCmprs(propcmpr, norm)
            async for _, nid, sref in layr.liftByPropValu(liftform, liftprop, cmprvals):
                yield nid, sref

    @stormfunc(readonly=True)
    async def liftByProp(self, propname, propvalu=None, propcmpr='='):
        iden = self.valu.get('iden')
        async for nid, _ in self._liftByProp(propname, propvalu=propvalu, propcmpr=propcmpr):
            yield await self.runt.view._joinStorNode(nid)

    @stormfunc(readonly=True)
    async def liftByNodeData(self, name):

        name = await tostr(name)

        iden = self.valu.get('iden')
        layr = self.runt.view.core.getLayer(iden)

        await self.runt.reqUserCanReadLayer(iden)

        async for nid, _, tomb in layr.liftByDataName(name):
            if not tomb:
                yield await self.runt.view._joinStorNode(nid)

    async def setStorNodeProp(self, nid, prop, valu):
        nid = await tonidbyts(nid)
        prop = await tostr(prop)
        valu = await tostor(valu)

        iden = self.valu.get('iden')
        layr = self.runt.view.core.getLayer(iden)
        self.runt.reqAdmin(mesg='setStorNodeProp() requires admin privileges.')
        meta = {'time': s_common.now(), 'user': self.runt.user.iden}
        return await layr.setStorNodeProp(nid, prop, valu, meta=meta)

    async def delStorNodeProp(self, nid, prop):
        nid = await tonidbyts(nid)
        prop = await tostr(prop)

        iden = self.valu.get('iden')
        layr = self.runt.view.core.getLayer(iden)
        self.runt.reqAdmin(mesg='delStorNodeProp() requires admin privileges.')
        meta = {'time': s_common.now(), 'user': self.runt.user.iden}
        return await layr.delStorNodeProp(nid, prop, meta=meta)

    async def delStorNode(self, nid):
        nid = await tonidbyts(nid)

        iden = self.valu.get('iden')
        layr = self.runt.view.core.getLayer(iden)
        self.runt.reqAdmin(mesg='delStorNode() requires admin privileges.')
        meta = {'time': s_common.now(), 'user': self.runt.user.iden}
        return await layr.delStorNode(nid, meta=meta)

    async def delNodeData(self, nid, name=None):
        nid = await tonidbyts(nid)
        name = await tostr(name, noneok=True)

        iden = self.valu.get('iden')
        layr = self.runt.view.core.getLayer(iden)
        self.runt.reqAdmin(mesg='delNodeData() requires admin privileges.')
        meta = {'time': s_common.now(), 'user': self.runt.user.iden}
        return await layr.delNodeData(nid, meta=meta, name=name)

    async def delEdge(self, n1nid, verb, n2nid):
        n1nid = await tonidbyts(n1nid)
        verb = await tostr(verb)
        n2nid = await tonidbyts(n2nid)

        iden = self.valu.get('iden')
        layr = self.runt.view.core.getLayer(iden)
        self.runt.reqAdmin(mesg='delEdge() requires admin privileges.')
        meta = {'time': s_common.now(), 'user': self.runt.user.iden}
        return await layr.delEdge(n1nid, verb, n2nid, meta=meta)

    async def _addPull(self, url, offs=0, queue_size=s_const.layer_pdef_qsize, chunk_size=s_const.layer_pdef_csize):
        url = await tostr(url)
        offs = await toint(offs)
        queue_size = await toint(queue_size)
        chunk_size = await toint(chunk_size)

        useriden = self.runt.user.iden
        layriden = self.valu.get('iden')

        if not self.runt.isAdmin(gateiden=layriden):
            mesg = '$layr.addPull() requires admin privs on the layer.'
            raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        self.runt.confirm(('telepath', 'open'))

        async with await s_telepath.openurl(url, reqvalidcert=self.runt.view.core.reqValidCert):
            pass

        pdef = {
            'url': url,
            'offs': offs,
            'soffs': offs,
            'user': useriden,
            'time': s_common.now(),
            'iden': s_common.guid(),
            'queue:size': queue_size,
            'chunk:size': chunk_size,
        }
        await self.runt.view.core.addLayrPull(layriden, pdef)
        return pdef

    async def _delPull(self, iden):
        iden = await tostr(iden)

        layriden = self.valu.get('iden')
        if not self.runt.isAdmin(gateiden=layriden):
            mesg = '$layr.delPull() requires admin privs on the top layer.'
            raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        await self.runt.view.core.delLayrPull(layriden, iden)

    async def _addPush(self, url, offs=0, queue_size=s_const.layer_pdef_qsize, chunk_size=s_const.layer_pdef_csize):
        url = await tostr(url)
        offs = await toint(offs)
        queue_size = await toint(queue_size)
        chunk_size = await toint(chunk_size)

        useriden = self.runt.user.iden
        layriden = self.valu.get('iden')

        if not self.runt.isAdmin(gateiden=layriden):
            mesg = '$layer.addPush() requires admin privs on the layer.'
            raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        self.runt.confirm(('telepath', 'open'))

        async with await s_telepath.openurl(url, reqvalidcert=self.runt.view.core.reqValidCert):
            pass

        pdef = {
            'url': url,
            'offs': offs,
            'soffs': offs,
            'user': useriden,
            'time': s_common.now(),
            'iden': s_common.guid(),
            'queue:size': queue_size,
            'chunk:size': chunk_size,
        }
        await self.runt.view.core.addLayrPush(layriden, pdef)
        return pdef

    async def _delPush(self, iden):
        iden = await tostr(iden)
        layriden = self.valu.get('iden')

        if not self.runt.isAdmin(gateiden=layriden):
            mesg = '$layer.delPush() requires admin privs on the layer.'
            raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        await self.runt.view.core.delLayrPush(layriden, iden)

    @stormfunc(readonly=True)
    async def _methGetFormcount(self):
        layriden = self.valu.get('iden')
        await self.runt.reqUserCanReadLayer(layriden)
        layr = self.runt.view.core.getLayer(layriden)
        return await layr.getFormCounts()

    @stormfunc(readonly=True)
    async def _methGetTagCount(self, tagname, formname=None):
        tagname = await tostr(tagname)
        formname = await tostr(formname, noneok=True)
        layriden = self.valu.get('iden')
        await self.runt.reqUserCanReadLayer(layriden)
        layr = self.runt.view.core.getLayer(layriden)
        return await layr.getTagCount(tagname, formname=formname)

    @stormfunc(readonly=True)
    async def _methGetPropCount(self, propname, valu=undef):
        propname = await tostr(propname)

        layriden = self.valu.get('iden')
        await self.runt.reqUserCanReadLayer(layriden)
        layr = self.runt.view.core.getLayer(layriden)

        if valu is not undef:
            valu = await tostor(valu)

        props = self.runt.model.reqPropList(propname)
        count = 0

        for prop in props:
            await asyncio.sleep(0)

            if valu is undef:
                if prop.isform:
                    count += layr.getPropCount(prop.name, None)
                else:
                    count += layr.getPropCount(prop.form.name, prop.name)
                continue

            norm, info = await prop.type.norm(valu, opts={'view': False})
            if prop.isform:
                count += layr.getPropValuCount(prop.name, None, prop.type.stortype, norm)
            else:
                count += layr.getPropValuCount(prop.form.name, prop.name, prop.type.stortype, norm)

        return count

    @stormfunc(readonly=True)
    async def _methGetPropArrayCount(self, propname, valu=undef):
        propname = await tostr(propname)

        layriden = self.valu.get('iden')
        await self.runt.reqUserCanReadLayer(layriden)
        layr = self.runt.view.core.getLayer(layriden)

        props = self.runt.model.reqPropList(propname)
        count = 0

        if not props[0].type.isarray:
            mesg = f'Property is not an array type: {propname}.'
            raise s_exc.BadTypeValu(mesg=mesg)

        if valu is not undef:
            valu = await tostor(valu)

        for prop in props:
            await asyncio.sleep(0)

            if valu is undef:
                if prop.isform:
                    count += layr.getPropArrayCount(prop.name, None)
                else:
                    count += layr.getPropArrayCount(prop.form.name, prop.name)
                continue

            atyp = prop.type.arraytype
            norm, info = await atyp.norm(valu, opts={'view': False})

            if prop.isform:
                count += layr.getPropArrayValuCount(prop.name, None, atyp.stortype, norm)
            else:
                count += layr.getPropArrayValuCount(prop.form.name, prop.name, atyp.stortype, norm)

        return count

    @stormfunc(readonly=True)
    async def _methGetTagPropCount(self, tag, propname, form=None, valu=undef):
        tag = await tostr(tag)
        propname = await tostr(propname)
        form = await tostr(form, noneok=True)

        prop = self.runt.view.core.model.reqTagProp(propname)

        layriden = self.valu.get('iden')
        await self.runt.reqUserCanReadLayer(layriden)
        layr = self.runt.view.core.getLayer(layriden)

        if valu is undef:
            return await layr.getTagPropCount(form, tag, prop.name)

        valu = await tostor(valu)
        norm, info = await prop.type.norm(valu, opts={'view': False})

        return layr.getTagPropValuCount(form, tag, prop.name, prop.type.stortype, norm)

    @stormfunc(readonly=True)
    async def _methGetPropValues(self, propname):
        propname = await tostr(propname)

        layriden = self.valu.get('iden')
        await self.runt.reqUserCanReadLayer(layriden)
        layr = self.runt.view.core.getLayer(layriden)

        props = self.runt.model.reqPropList(propname)

        genrs = []
        lastvalu = None

        for prop in props:
            if prop.isform:
                formname = prop.name
                propname = None
            else:
                formname = prop.form.name
                propname = prop.name

            genrs.append(layr.iterPropValues(formname, propname, prop.type.stortype))

        async for _, valu in s_common.merggenr2(genrs):
            if valu == lastvalu:
                continue

            lastvalu = valu
            yield valu

    @stormfunc(readonly=True)
    async def _methLayerEdited(self):
        layr = self.runt.view.core.reqLayer(self.valu.get('iden'))
        return layr.lastedittime

    @stormfunc(readonly=True)
    async def getStorNode(self, nid):
        nid = await tonidbyts(nid)
        layriden = self.valu.get('iden')
        await self.runt.reqUserCanReadLayer(layriden)
        layr = self.runt.view.core.getLayer(layriden)

        return layr.getStorNode(nid)

    @stormfunc(readonly=True)
    async def getStorNodes(self):
        layriden = self.valu.get('iden')
        await self.runt.reqUserCanReadLayer(layriden)
        layr = self.runt.view.core.getLayer(layriden)

        async for nid, sode in layr.getStorNodes():
            yield (s_common.int64un(nid), sode)

    @stormfunc(readonly=True)
    async def getStorNodesByForm(self, form):
        form = await tostr(form)
        if self.runt.view.core.model.form(form) is None:
            raise s_exc.NoSuchForm.init(form)

        layriden = self.valu.get('iden')
        await self.runt.reqUserCanReadLayer(layriden)
        layr = self.runt.view.core.getLayer(layriden)

        async for nid, sode in layr.getStorNodesByForm(form):
            yield (s_common.int64un(nid), sode)

    @stormfunc(readonly=True)
    async def getStorNodesByProp(self, propname, propvalu=None, propcmpr='='):
        async for nid, sref in self._liftByProp(propname, propvalu=propvalu, propcmpr=propcmpr):
            yield s_common.int64un(nid), copy.deepcopy(sref.sode)

    @stormfunc(readonly=True)
    async def hasEdge(self, n1nid, verb, n2nid):
        n1nid = await tonidbyts(n1nid)
        verb = await tostr(verb)
        n2nid = await tonidbyts(n2nid)
        layriden = self.valu.get('iden')
        await self.runt.reqUserCanReadLayer(layriden)
        layr = self.runt.view.core.getLayer(layriden)
        return await layr.hasNodeEdge(n1nid, verb, n2nid)

    @stormfunc(readonly=True)
    async def getEdges(self):
        layriden = self.valu.get('iden')
        await self.runt.reqUserCanReadLayer(layriden)
        layr = self.runt.view.core.getLayer(layriden)
        async for n1nid, abrv, n2nid, tomb in layr.getEdges():
            verb = self.runt.view.core.getAbrvIndx(abrv)[0]
            yield (s_common.int64un(n1nid), verb, s_common.int64un(n2nid), tomb)

    @stormfunc(readonly=True)
    async def getEdgesByN1(self, nid, verb=None):
        nid = await tonidbyts(nid)
        verb = await tostr(verb, noneok=True)

        layriden = self.valu.get('iden')
        await self.runt.reqUserCanReadLayer(layriden)
        layr = self.runt.view.core.getLayer(layriden)

        async for abrv, n2nid, tomb in layr.iterNodeEdgesN1(nid, verb=verb):
            verb = self.runt.view.core.getAbrvIndx(abrv)[0]
            yield (verb, s_common.int64un(n2nid), tomb)

    @stormfunc(readonly=True)
    async def getEdgesByN2(self, nid, verb=None):
        nid = await tonidbyts(nid)
        verb = await tostr(verb, noneok=True)

        layriden = self.valu.get('iden')
        await self.runt.reqUserCanReadLayer(layriden)
        layr = self.runt.view.core.getLayer(layriden)

        async for abrv, n1nid, tomb in layr.iterNodeEdgesN2(nid, verb=verb):
            verb = self.runt.view.core.getAbrvIndx(abrv)[0]
            yield (verb, s_common.int64un(n1nid), tomb)

    async def delTombstone(self, nid, tombtype, tombinfo):
        nid = await tonidbyts(nid)
        tombtype = await toprim(tombtype)
        tombinfo = await toprim(tombinfo)

        # tombstones are removed by writing an edit, which always lands in the write
        # layer of the current view, so refuse to imply otherwise for another layer.
        layriden = self.valu.get('iden')
        if layriden != self.runt.view.wlyr.iden:
            mesg = 'delTombstone() may only be called on the write layer of the current view.'
            raise s_exc.BadArg(mesg=mesg, iden=layriden)

        return await self.runt.view.delTombstone(nid, tombtype, tombinfo, runt=self.runt)

    @stormfunc(readonly=True)
    async def getTombstones(self):
        layriden = self.valu.get('iden')
        await self.runt.reqUserCanReadLayer(layriden)
        layr = self.runt.view.core.getLayer(layriden)

        async for item in layr.iterTombstones():
            yield item

    @stormfunc(readonly=True)
    async def getEdgeTombstones(self, verb=None):
        layriden = self.valu.get('iden')
        await self.runt.reqUserCanReadLayer(layriden)
        layr = self.runt.view.core.getLayer(layriden)

        async for item in layr.iterEdgeTombstones(verb=verb):
            yield item

    @stormfunc(readonly=True)
    async def getNodeData(self, nid):
        nid = await tonidbyts(nid)
        layriden = self.valu.get('iden')
        await self.runt.reqUserCanReadLayer(layriden)
        layr = self.runt.view.core.getLayer(layriden)

        async for abrv, valu, tomb in layr.iterNodeData(nid):
            yield self.runt.view.core.getAbrvIndx(abrv)[0], valu, tomb

    @stormfunc(readonly=True)
    async def _methLayerGet(self, name, defv=None):
        match name:
            case 'pushs':
                pushs = copy.deepcopy(self.valu.get('pushs', {}))
                for iden, pdef in pushs.items():
                    _fillLayrPdef(self.runt, iden, pdef, 0)
                return pushs

            case 'pulls':
                pulls = copy.deepcopy(self.valu.get('pulls', {}))
                for iden, pdef in pulls.items():
                    _fillLayrPdef(self.runt, iden, pdef, 0)
                return pulls

            case _:
                ldef = await self.value()
                return ldef.get(name, defv)

    async def _methLayerSet(self, name, valu):
        name = await tostr(name)

        if name in ('name', 'desc'):
            if valu is undef:
                valu = None
            else:
                valu = await tostr(await toprim(valu), noneok=True)

        elif name == 'cache:size':
            valu = await toint(valu)

        elif name == 'readonly':
            valu = await tobool(valu)

        else:
            mesg = f'Layer does not support setting: {name}'
            raise s_exc.BadOptValu(mesg=mesg)

        layriden = self.valu.get('iden')
        self.runt.confirm(('layer', 'set', name), gateiden=layriden)
        valu = await self.runt.view.core.reqLayer(layriden).setLayerInfo(name, valu)
        self.valu[name] = valu

    async def value(self):
        ldef = copy.deepcopy(self.valu)
        pushs = ldef.get('pushs')
        if pushs is not None:
            for iden, pdef in pushs.items():
                _fillLayrPdef(self.runt, iden, pdef, -1)

        pulls = ldef.get('pulls')
        if pulls is not None:
            for iden, pdef in pulls.items():
                _fillLayrPdef(self.runt, iden, pdef, -1)

        return ldef

    @stormfunc(readonly=True)
    async def _methLayerRepr(self):
        iden = self.valu.get('iden')
        name = self.valu.get('name', 'unnamed')
        creator = self.valu.get('creator')
        readonly = self.valu.get('readonly')
        return f'Layer: {iden} (name: {name}) readonly: {readonly} creator: {creator}'

    async def verify(self, config=None):

        config = await toprim(config)

        iden = self.valu.get('iden')
        layr = self.runt.view.core.getLayer(iden)
        async for mesg in layr.verify(config=config):
            yield mesg

    async def _gtorPushs(self):
        return LayerPushs(self.runt, self.valu.get('iden'))

    async def _gtorPulls(self):
        return LayerPulls(self.runt, self.valu.get('iden'))

def _getLayrPdef(runt, layriden, name, iden):
    '''Return a layer push or pull config by iden, or None.'''
    layr = runt.view.core.reqLayer(layriden)
    pdefs = layr.layrinfo.get(name)
    if pdefs is None:
        return None

    return pdefs.get(iden)

def _getLayrPdefIdens(runt, layriden, name):
    '''Return the idens of a layer's push or pull configs.'''
    layr = runt.view.core.reqLayer(layriden)
    pdefs = layr.layrinfo.get(name)
    if pdefs is None:
        return ()

    return list(pdefs.keys())

def _fillLayrPdef(runt, iden, pdef, defoffs):
    '''Fill in the start offset, current offset, and enabled state of a layer push or pull config.'''
    pdef['soffs'] = pdef.get('soffs', pdef.get('offs', 0))
    pdef['enabled'] = pdef.get('enabled', True)
    pdef['offs'] = runt.view.core.layeroffs.get(iden, defoffs)
    return pdef

class LayerPushPull(Prim):
    '''
    The shared implementation of the layer push and pull configuration types.
    '''
    _storm_locals = (
        {'name': 'iden', 'desc': 'The iden of the configuration.', 'type': 'str'},
        {'name': 'url', 'desc': 'The telepath URL of the remote layer or feed, with any password hidden.',
         'type': {'type': 'gtor', '_gtorfunc': '_gtorUrl', 'returns': {'type': 'str'}}},
        {'name': 'soffs', 'desc': 'The layer offset the configuration started from.',
         'type': {'type': 'gtor', '_gtorfunc': '_gtorSoffs', 'returns': {'type': 'int'}}},
        {'name': 'offs', 'desc': 'The current offset of the configuration, or -1 if nothing has been synced.',
         'type': {'type': 'gtor', '_gtorfunc': '_gtorOffs', 'returns': {'type': 'int'}}},
        {'name': 'enabled', 'desc': '''
            Set to true if the configuration is enabled.

            Setting this to false stops the configuration, and setting it to true starts it again
            from its current offset. Setting it requires admin privileges on the layer, and setting
            it to true also requires the `telepath.open` permission.
            ''',
         'type': {'type': ['gtor', 'stor'], '_gtorfunc': '_gtorEnabled', '_storfunc': '_storEnabled',
                  'returns': {'type': 'boolean'}}},
        {'name': 'creator', 'desc': 'The iden of the user who added the configuration.',
         'type': {'type': 'gtor', '_gtorfunc': '_gtorCreator', 'returns': {'type': 'str'}}},
        {'name': 'created', 'desc': 'The time the configuration was created.',
         'type': {'type': 'gtor', '_gtorfunc': '_gtorCreated', 'returns': {'type': 'time'}}},
    )
    _ismutable = False
    _layr_field_name = None

    def __init__(self, runt, layriden, iden, path=None):
        Prim.__init__(self, iden, path=path)
        self.runt = runt
        self.layriden = layriden

        self.locls['iden'] = iden

        self.gtors.update({
            'url': self._gtorUrl,
            'offs': self._gtorOffs,
            'soffs': self._gtorSoffs,
            'enabled': self._gtorEnabled,
            'creator': self._gtorCreator,
            'created': self._gtorCreated,
        })

        self.stors['enabled'] = self._storEnabled

    def __hash__(self):
        return hash((self._storm_typename, self.layriden, self.valu))

    def _reqPdef(self):
        pdef = _getLayrPdef(self.runt, self.layriden, self._layr_field_name, self.valu)
        if pdef is None:
            mesg = f'No {self._storm_typename} configuration with iden: {self.valu}'
            raise s_exc.NoSuchIden(mesg=mesg, iden=self.valu)

        return pdef

    async def _gtorUrl(self):
        return s_urlhelp.sanitizeUrl(self._reqPdef().get('url'))

    def _getPdef(self):
        return _fillLayrPdef(self.runt, self.valu, dict(self._reqPdef()), -1)

    async def _gtorOffs(self):
        return self._getPdef()['offs']

    async def _gtorSoffs(self):
        return self._getPdef()['soffs']

    async def _gtorEnabled(self):
        return self._getPdef()['enabled']

    async def _gtorCreator(self):
        return self._reqPdef().get('user')

    async def _gtorCreated(self):
        return self._reqPdef().get('time')

    async def _storEnabled(self, enabled):
        if not self.runt.isAdmin(gateiden=self.layriden):
            mesg = f'Setting enabled on a {self._storm_typename} requires admin privs on the layer.'
            raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        enabled = await tobool(enabled)
        if enabled:
            self.runt.confirm(('telepath', 'open'))

        info = {'enabled': enabled}
        if self._layr_field_name == 'pushs':
            await self.runt.view.core.modLayrPush(self.layriden, self.valu, info)
        else:
            await self.runt.view.core.modLayrPull(self.layriden, self.valu, info)

    async def value(self):
        pdef = _fillLayrPdef(self.runt, self.valu, copy.deepcopy(self._reqPdef()), -1)
        pdef['url'] = s_urlhelp.sanitizeUrl(pdef.get('url'))
        return pdef

    async def stormrepr(self):
        url = await self._gtorUrl()
        return f'{self._storm_typename}: {self.valu} ({url})'

@registry.registerType
class LayerPush(LayerPushPull):
    '''
    Implements the Storm API for a layer push configuration.
    '''
    _storm_typename = 'layer:push'
    _layr_field_name = 'pushs'

@registry.registerType
class LayerPull(LayerPushPull):
    '''
    Implements the Storm API for a layer pull configuration.
    '''
    _storm_typename = 'layer:pull'
    _layr_field_name = 'pulls'

class LayerPushPulls(Prim):
    '''
    The shared implementation of the layer push and pull configuration container types.
    '''
    _ismutable = False
    _layr_field_name = None
    _layr_item_ctor = None

    def __init__(self, runt, layriden, path=None):
        Prim.__init__(self, layriden, path=path)
        self.runt = runt

    def __hash__(self):
        return hash((self._storm_typename, self.valu))

    def __len__(self):
        return len(_getLayrPdefIdens(self.runt, self.valu, self._layr_field_name))

    async def bool(self):
        return bool(len(self))

    async def deref(self, name):
        iden = await tostr(name)
        if _getLayrPdef(self.runt, self.valu, self._layr_field_name, iden) is None:
            mesg = f'No {self._layr_item_ctor._storm_typename} configuration with iden: {iden}'
            raise s_exc.NoSuchIden(mesg=mesg, iden=iden)

        return self._layr_item_ctor(self.runt, self.valu, iden)

    async def iter(self):
        for iden in _getLayrPdefIdens(self.runt, self.valu, self._layr_field_name):
            yield iden, self._layr_item_ctor(self.runt, self.valu, iden)

    async def value(self):
        retn = {}
        for iden in _getLayrPdefIdens(self.runt, self.valu, self._layr_field_name):
            retn[iden] = await self._layr_item_ctor(self.runt, self.valu, iden).value()

        return retn

    async def stormrepr(self):
        return f'{self._storm_typename}: {await self.value()}'

@registry.registerType
class LayerPushs(LayerPushPulls):
    '''
    Implements the Storm API for the push configurations of a layer.

    Iterating yields (iden, `layer:push`) tuples, and a `layer:push` may be
    dereferenced by its iden. A missing iden raises `NoSuchIden`.
    '''
    _storm_typename = 'layer:pushs'
    _layr_field_name = 'pushs'
    _layr_item_ctor = LayerPush

@registry.registerType
class LayerPulls(LayerPushPulls):
    '''
    Implements the Storm API for the pull configurations of a layer.

    Iterating yields (iden, `layer:pull`) tuples, and a `layer:pull` may be
    dereferenced by its iden. A missing iden raises `NoSuchIden`.
    '''
    _storm_typename = 'layer:pulls'
    _layr_field_name = 'pulls'
    _layr_item_ctor = LayerPull

@registry.registerLib
class LibView(Lib):
    '''
    A Storm Library for interacting with Views in the Cortex.
    '''
    _storm_lib_path = ('view',)
    _storm_locals = (
        {'name': 'add', 'desc': 'Add a View to the Cortex.',
         'type': {'type': 'function', '_funcname': '_methViewAdd',
                  'args': (
                      {'name': 'layers', 'type': 'list', 'desc': 'A list of layer idens which make up the view.', },
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the view.', 'default': None, },
                  ),
                  'returns': {'type': 'view', 'desc': 'A `view` object representing the new View.', }}},
        {'name': 'del', 'desc': 'Delete a View from the Cortex.',
         'type': {'type': 'function', '_funcname': '_methViewDel',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden of the View to delete.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'get', 'desc': 'Get a View from the Cortex. Raises `NoSuchView` if no '
                                'such view exists or the user cannot read it.',
         'type': {'type': 'function', '_funcname': '_methViewGet',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'default': None,
                        'desc': 'The iden of the View to get. If not specified, returns the current View.', },
                  ),
                  'returns': {'type': 'view', 'desc': 'The storm view object.', }}},
        {'name': 'list', 'desc': 'List the Views in the Cortex.',
         'type': {'type': 'function', '_funcname': '_methViewList',
                  'args': (
                      {'name': 'deporder', 'type': 'boolean', 'default': False,
                        'desc': 'Return the lists in bottom-up dependency order.', },
                  ),
                  'returns': {'type': 'list', 'desc': 'List of `view` objects.', }}},
    )

    def getObjLocals(self):
        return {
            'add': self._methViewAdd,
            'del': self._methViewDel,
            'get': self._methViewGet,
            'list': self._methViewList,
        }

    async def _methViewAdd(self, layers, name=None):
        name = await tostr(name, noneok=True)
        layers = await toprim(layers)

        vdef = {
            'creator': self.runt.user.iden,
            'layers': layers,
        }

        if name is not None:
            vdef['name'] = name

        for layriden in layers:
            await self.runt.reqUserCanReadLayer(layriden)

        self.runt.confirm(('view', 'add'))
        vdef = await self.runt.view.core.addView(vdef)
        return View(self.runt, vdef, path=self.path)

    async def _methViewDel(self, iden):
        iden = await tostr(iden)
        self.runt.confirm(('view', 'del'), gateiden=iden)
        return await self.runt.view.core.delView(iden)

    @stormfunc(readonly=True)
    async def _methViewGet(self, iden=None):
        iden = await tostr(iden, noneok=True)
        explicit = iden is not None
        if iden is None:
            iden = self.runt.view.iden

        vdef = await self.runt.view.core.getViewDef(iden)

        # a view the user cannot read is hidden the same as a missing one, so we
        # do not leak its existence. $lib.view.list() filters the same way.
        if vdef is None or (explicit and not self.runt.allowed(('view', 'read'), gateiden=iden)):
            raise s_exc.NoSuchView(mesg=f'No view with {iden=}', iden=iden)

        return View(self.runt, vdef, path=self.path)

    @stormfunc(readonly=True)
    async def _methViewList(self, deporder=False):
        deporder = await tobool(deporder)
        viewdefs = await self.runt.view.core.getViewDefs(deporder=deporder)
        return [View(self.runt, vdef, path=self.path) for vdef in viewdefs
                if self.runt.allowed(('view', 'read'), gateiden=vdef['iden'])]

@registry.registerType
class View(Prim):
    '''
    Implements the Storm api for a View instance.
    '''
    _storm_locals = (
        {'name': 'iden', 'desc': 'The iden of the View.', 'type': 'str', },
        {'name': 'layers', 'desc': 'The `layer` objects associated with the `view`.', 'type': 'list', },
        {'name': 'parent', 'desc': 'The parent View. Will be `(null)` if the view is not a fork.', 'type': 'str'},
        {'name': 'triggers', 'desc': 'The `trigger` objects associated with the `view`.',
         'type': 'list', },
        {'name': 'children', 'desc': 'Yield Views which are children of this View.',
         'type': {'type': 'function', '_funcname': '_methGetChildren',
                  'returns': {'name': 'yields', 'type': 'view', 'desc': 'Child Views.', }}},
        {'name': 'set', 'desc': '''
            Set a view configuration option.

            Current runtime updatable view options include:

                name (str)
                    A terse name for the View.

                desc (str)
                    A description of the View.

                parent (str)
                    The parent View iden.

                protected (bool)
                    Setting to `(true)` will prevent the layer from being merged or deleted.

                layers (list(str))
                    Set the list of layer idens for a non-forked view. Layers are specified
                    in precedence order with the first layer in the list being the write layer.

                quorum (dict)
                    A dictionary of the quorum settings which require users to vote on merges.

                    ::

                        {
                            "count": <int>,
                            "roles": [ <roleid>, ... ]
                        }

                    Once quorum is enabled for a view, any forks must use the setMergeRequest()
                    API to request that the child view is merged. The $view.addMergeVote() API
                    is used for users to add their votes if they have been granted one of the
                    roles listed. Once the number of approvals are met and there are no vetoes, a
                    background process will kick off which merges the nodes and ultimately deletes
                    the view and top layer.

            To maintain consistency with the view.fork() semantics, setting the "parent"
            option on a view has a few limitations:

                * The view must not already have a parent
                * The view must not have more than 1 layer
         ''',
         'type': {'type': 'function', '_funcname': '_methViewSet',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the value to set.', },
                      {'name': 'valu', 'type': 'prim', 'desc': 'The value to set.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'get', 'desc': 'Get a view configuration option.',
         'type': {'type': 'function', '_funcname': '_methViewGet',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'Name of the value to get.', },
                      {'name': 'defv', 'type': 'prim', 'default': None,
                       'desc': 'The default value returned if the name is not set in the View.', }
                  ),
                  'returns': {'type': 'prim', 'desc': 'The value requested or the default value.', }}},
        {'name': 'fork', 'desc': 'Fork a View in the Cortex.',
         'type': {'type': 'function', '_funcname': '_methViewFork',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the new view.', 'default': None, },
                  ),
                  'returns': {'type': 'view', 'desc': 'The `view` object for the new View.', }}},
        {'name': 'insertParentFork', 'desc': 'Insert a new View between a forked View and its parent.',
         'type': {'type': 'function', '_funcname': '_methViewInsertParentFork',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the new View.', 'default': None},
                  ),
                  'returns': {'type': 'view', 'desc': 'The `view` object for the new View.', }}},
        {'name': 'insertChildFork', 'desc': '''
            Insert a new View between this View and all of its child Views.

            Only admin permissions on this View are required, and every child View is
            re-parented, including Views owned by other users. The new View receives a
            copy of this View's quorum, so pending merge requests on the re-parented
            child Views now target the new View. Child Views which are currently
            merging are left under this View.''',
         'type': {'type': 'function', '_funcname': '_methViewInsertChildFork',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the new View.', 'default': None},
                  ),
                  'returns': {'type': 'view', 'desc': 'The `view` object for the new View.', }}},
        {'name': 'repr', 'desc': 'Get a string representation of the View.',
         'type': {'type': 'function', '_funcname': '_methViewRepr',
                  'returns': {'type': 'list', 'desc': 'A list of lines that can be printed, representing a View.', }}},
        {'name': 'merge', 'desc': '''
            Schedule a merge of a forked View back into its parent View.

            The forking layer is flipped to read-only and the merge runs as
            a background task that resumes automatically across Cortex
            restarts. The call returns immediately with the merge info; the
            forked View and its top layer are removed once the merge
            completes.''',
         'type': {'type': 'function', '_funcname': '_methViewMerge',
                  'args': (
                    {'name': 'force', 'type': 'boolean', 'default': False, 'desc': 'Force the view to merge if possible.'},
                  ),
                  'returns': {'type': 'dict', 'desc': 'The newly created merge info.'}}},
        {'name': 'getEdges', 'desc': 'Get node information for Edges in the View.',
         'type': {'type': 'function', '_funcname': '_methGetEdges',
                  'args': (
                      {'name': 'verb', 'type': 'str', 'desc': 'The name of the Edges verb to iterate over.',
                       'default': None, },
                  ),
                  'returns': {'name': 'Yields', 'type': 'list',
                              'desc': 'Yields tuples containing the source nid, verb, and destination nid.', }}},
        {'name': 'wipeLayer', 'desc': 'Delete all nodes and nodedata from the write layer. Triggers will be run.',
         'type': {'type': 'function', '_funcname': '_methWipeLayer',
                  'returns': {'type': 'null', }}},
        {'name': 'swapLayer', 'desc': 'Swaps the top layer for a fresh one and deletes the old layer.',
         'type': {'type': 'function', '_funcname': '_methSwapLayer',
                  'returns': {'type': 'null', }}},
        {'name': 'addNode', 'desc': '''Transactionally add a single node and all it's properties. If any validation fails, no changes are made.''',
         'type': {'type': 'function', '_funcname': 'addNode',
                  'args': (
                      {'name': 'form', 'type': 'str', 'desc': 'The form name.'},
                      {'name': 'valu', 'type': 'prim', 'desc': 'The primary property value.'},
                      {'name': 'props', 'type': 'dict', 'desc': 'An optional dictionary of props.', 'default': None},
                  ),
                  'returns': {'type': 'node', 'desc': 'The node if the view is the current view, otherwise null.', }}},
        {'name': 'addNodeEdits', 'desc': 'Add NodeEdits to the view.',
         'type': {'type': 'function', '_funcname': '_methAddNodeEdits',
                  'args': (
                      {'name': 'edits', 'type': 'list', 'desc': 'A list of nodeedits.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'getEdgeVerbs', 'desc': 'Get the Edge verbs which exist in the View.',
         'type': {'type': 'function', '_funcname': '_methGetEdgeVerbs',
                  'returns': {'name': 'Yields', 'type': 'str',
                              'desc': 'Yields the edge verbs used by Layers which make up the View.', }}},
        {'name': 'getFormCounts', 'desc': '''
            Get the formcounts for the View.

            Example:
                Get the formcounts for the current View::

                    $counts = $lib.view.get().getFormCounts()''',
         'type': {'type': 'function', '_funcname': '_methGetFormcount',
                  'returns':
                      {'type': 'dict',
                       'desc': "Dictionary containing form names and the count of the nodes in the View's Layers.", }}},

        {'name': 'getTagCount',
         'desc': '''
            Get the number of tag rows in the View for a specific tag and optional form.

            Notes:
               This is a fast approximate count calculated by summing the number of tag
               rows in each layer of the view. Tags which are present in more than one
               layer will still be included in the count for each layer, and a tag removed
               in a higher layer is not subtracted. A tag or form name which does not exist
               counts zero rather than raising, and neither name is normalized.

            Example:
                Get the number of nodes with the `foo.bar` tag in the current View::

                    $count = $lib.view.get().getTagCount(foo.bar)''',
         'type': {'type': 'function', '_funcname': '_methGetTagCount',
                  'args': (
                      {'name': 'tagname', 'type': 'str', 'desc': 'The name of the tag to look up.', },
                      {'name': 'formname', 'type': 'str', 'desc': 'The form to constrain the look up by.',
                       'default': None, },
                  ),
                  'returns': {'type': 'int', 'desc': 'The count of tag rows.', }}},

        {'name': 'getPropCount',
         'desc': '''
            Get the number of nodes in the View with a specific property and optional value.

            Notes:
               This is a fast approximate count calculated by summing the number of
               nodes with the property value in each layer of the view. Property values
               which are overwritten by different values in higher layers will still
               be included in the count. When `valu` is provided, only the `=` (exact)
               and `^=` (prefix) comparators are supported.
            ''',
         'type': {'type': 'function', '_funcname': '_methGetPropCount',
                  'args': (
                      {'name': 'propname', 'type': 'str', 'desc': 'The property name to look up.', },
                      {'name': 'valu', 'type': 'any', 'default': '$lib.undef',
                       'desc': 'The value of the property to look up.', },
                      {'name': 'cmpr', 'type': 'str', 'default': '=',
                       'desc': 'The comparator to use with valu. Only = and ^= are supported.', },
                      {'name': 'type', 'type': 'str', 'default': '$lib.undef',
                       'desc': 'For a polymorphic property, count only values of this member type '
                               '(cannot be combined with valu).', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The count of nodes.', }}},

        {'name': 'getPropArrayCount',
         'desc': '''
            Get the number of individual array property values in the View for the given array property name.

            Notes:
               This is a fast approximate count calculated by summing the number of
               array property values in each layer of the view. Property values
               which are overwritten by different values in higher layers will
               still be included in the count.
            ''',
         'type': {'type': 'function', '_funcname': '_methGetPropArrayCount',
                  'args': (
                      {'name': 'propname', 'type': 'str', 'desc': 'The property name to look up.', },
                      {'name': 'valu', 'type': 'any', 'default': '$lib.undef',
                       'desc': 'The value in the array property to look up.', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The count of nodes.', }}},

        {'name': 'getTagPropCount',
         'desc': '''
            Get the number of nodes in the View with the given tag property and optional value.

            Notes:
               This is a fast approximate count calculated by summing the number of
               nodes with the tag property value in each layer of the view.
               Values which are overwritten by different values in higher layers
               will still be included in the count.
            ''',
         'type': {'type': 'function', '_funcname': '_methGetTagPropCount',
                  'args': (
                      {'name': 'tag', 'type': 'str', 'desc': 'The tag to look up.', },
                      {'name': 'propname', 'type': 'str', 'desc': 'The property name to look up.', },
                      {'name': 'form', 'type': 'str', 'default': None,
                       'desc': 'The optional form to look up.', },
                      {'name': 'valu', 'type': 'any', 'default': '$lib.undef',
                       'desc': 'The value of the property to look up.', },
                  ),
                  'returns': {'type': 'int', 'desc': 'The count of nodes.', }}},

        {'name': 'getPropValues',
         'desc': '''
            Yield unique property values in the view for the given form or property name.

            Notes:
                When `valu` is provided, only the `=` (exact) and `^=` (prefix) comparators are
                supported. For a polymorphic property, `type` restricts the results to a single
                member type.
            ''',
         'type': {'type': 'function', '_funcname': '_methGetPropValues',
                  'args': (
                      {'name': 'propname', 'type': 'str', 'desc': 'The property or form name to look up.', },
                      {'name': 'valu', 'type': 'any', 'default': '$lib.undef',
                       'desc': 'An optional value to filter results using the specified comparator.', },
                      {'name': 'cmpr', 'type': 'str', 'default': '=',
                       'desc': 'The comparator to use with valu. Only = and ^= are supported.', },
                      {'name': 'limit', 'type': 'int', 'default': '$lib.undef',
                       'desc': 'An optional maximum number of values to yield.', },
                      {'name': 'type', 'type': 'str', 'default': '$lib.undef',
                       'desc': 'For a polymorphic property, restrict results to this member type name.', },
                  ),
                  'returns': {'name': 'yields', 'type': 'any', 'desc': 'Unique property values.', }}},

        {'name': 'detach', 'desc': 'Detach the view from its parent. WARNING: This cannot be reversed.',
         'type': {'type': 'function', '_funcname': 'detach',
                  'args': (),
                  'returns': {'type': 'null', }}},

        {'name': 'getMergeRequestSummary',
         'desc': 'Return the merge request, votes, parent quorum definition, and current layer offset.',
         'type': {'type': 'function', '_funcname': 'getMergeRequestSummary',
                  'args': (),
                  'returns': {'type': 'dict', 'desc': 'The summary info.'}}},

        {'name': 'getMergeRequest', 'desc': 'Return the existing merge request or null.',
         'type': {'type': 'function', '_funcname': 'getMergeRequest',
                  'args': (),
                  'returns': {'type': 'dict', 'desc': 'The merge request.'}}},

        {'name': 'setMergeRequest', 'desc': 'Setup a merge request for the view in the current state.',
         'type': {'type': 'function', '_funcname': 'setMergeRequest',
                  'args': (
                      {'name': 'comment', 'type': 'str', 'default': None,
                       'desc': 'A text comment to include in the merge request.'},
                  ),
                  'returns': {'type': 'dict', 'desc': 'The newly created merge request.'}}},
        {'name': 'delMergeRequest', 'desc': 'Remove the existing merge request.',
         'type': {'type': 'function', '_funcname': 'delMergeRequest',
                  'args': (),
                  'returns': {'type': 'dict', 'desc': 'The deleted merge request.'}}},

        {'name': 'setMergeVote', 'desc': 'Register a vote for or against the current merge request.',
         'type': {'type': 'function', '_funcname': 'setMergeVote',
                  'args': (
                      {'name': 'approved', 'type': 'boolean', 'default': True,
                       'desc': 'Set to (true) to approve the merge or (false) to veto it.'},
                      {'name': 'comment', 'type': 'str', 'default': None,
                       'desc': 'A comment attached to the vote.'},
                  ),
                  'returns': {'type': 'dict', 'desc': 'The vote record that was created.'}}},

        {'name': 'delMergeVote', 'desc': '''
            Remove a previously created merge vote.

            Notes:
                The default use case removes a vote cast by the current user. Specifying the useriden
                parameter allows you to remove a vote cast by another user but requires global admin
                permissions.
         ''',
         'type': {'type': 'function', '_funcname': 'delMergeVote',
                  'args': (
                      {'name': 'useriden', 'type': 'str', 'default': None,
                       'desc': 'Delete a merge vote by a different user.'},
                  ),
                  'returns': {'type': 'dict', 'desc': 'The vote record that was removed.'}}},
        {'name': 'getMerges', 'desc': 'Yields previously successful merges into the view.',
         'type': {'type': 'function', '_funcname': 'getMerges',
                  'args': (),
                  'returns': {'name': 'Yields', 'type': 'dict',
                              'desc': 'Yields previously successful merges into the view.'}}},
        {'name': 'getMergingViews', 'desc': 'Get a list of idens of Views that have open merge requests to this View.',
         'type': {'type': 'function', '_funcname': 'getMergingViews',
                  'args': (),
                  'returns': {'name': 'idens', 'type': 'list', 'desc': 'The list of View idens that have an open merge request into this View.'}}},
        {'name': 'setMergeVoteComment', 'desc': 'Set the comment associated with your vote on a merge request.',
         'type': {'type': 'function', '_funcname': 'setMergeVoteComment',
                  'args': ({'name': 'comment', 'type': 'str', 'desc': 'The text comment to set for the merge vote'},),
                  'returns': {'type': 'dict', 'desc': 'The fully updated vote record.'}}},
        {'name': 'setMergeComment', 'desc': 'Set the main comment/description of a merge request.',
         'type': {'type': 'function', '_funcname': 'setMergeComment',
                  'args': ({'name': 'comment', 'type': 'str', 'desc': 'The text comment to set for the merge request'}, ),
                  'returns': {'type': 'dict', 'desc': 'The updated merge request.'}}},
    )
    _storm_typename = 'view'
    _ismutable = False

    def __init__(self, runt, vdef, path=None):
        Prim.__init__(self, vdef, path=path)
        self.runt = runt
        self.locls.update(self.getObjLocals())
        self.locls.update({
            'iden': self.valu.get('iden'),
            'parent': self.valu.get('parent'),
            'triggers': [Trigger(self.runt, tdef) for tdef in self.valu.get('triggers')],
            'layers': [Layer(self.runt, ldef, path=self.path) for ldef in self.valu.get('layers')],
        })

    def __hash__(self):
        return hash((self._storm_typename, self.locls['iden']))

    def getObjLocals(self):
        return {
            'set': self._methViewSet,
            'get': self._methViewGet,
            'repr': self._methViewRepr,
            'merge': self._methViewMerge,
            'detach': self.detach,
            'addNode': self.addNode,
            'children': self._methGetChildren,
            'getEdges': self._methGetEdges,
            'wipeLayer': self._methWipeLayer,
            'swapLayer': self._methSwapLayer,
            'getTagCount': self._methGetTagCount,
            'addNodeEdits': self._methAddNodeEdits,
            'getEdgeVerbs': self._methGetEdgeVerbs,
            'getFormCounts': self._methGetFormcount,
            'getPropCount': self._methGetPropCount,
            'getPropValues': self._methGetPropValues,
            'getTagPropCount': self._methGetTagPropCount,
            'getPropArrayCount': self._methGetPropArrayCount,

            'fork': self._methViewFork,
            'insertParentFork': self._methViewInsertParentFork,
            'insertChildFork': self._methViewInsertChildFork,

            'getMerges': self.getMerges,
            'delMergeVote': self.delMergeVote,
            'setMergeVote': self.setMergeVote,
            'setMergeVoteComment': self.setMergeVoteComment,
            'getMergeRequest': self.getMergeRequest,
            'getMergeRequestSummary': self.getMergeRequestSummary,
            'delMergeRequest': self.delMergeRequest,
            'setMergeRequest': self.setMergeRequest,
            'setMergeComment': self.setMergeComment,
            'getMergingViews': self.getMergingViews,
        }

    async def addNode(self, form, valu, props=None):
        form = await tostr(form)
        valu = await tostor(valu)
        props = await tostor(props)

        viewiden = self.valu.get('iden')

        view = self.runt.view.core.getView(viewiden)
        layriden = view.wlyr.iden

        # check that the user can read from the view
        # ( to emulate perms check for being able to run storm at all )
        self.runt.confirm(('view', 'read'), gateiden=viewiden)

        self.runt.confirm(('node', 'add', form), gateiden=layriden)
        if props is not None:
            for propname in props.keys():
                self.runt.confirm(('node', 'prop', 'set', form, propname), gateiden=layriden)

        if viewiden == self.runt.view.iden:
            return await self.runt.view.addNode(form, valu, props=props)
        else:
            await view.addNode(form, valu, props=props, user=self.runt.user)

    async def detach(self):

        view = self._reqView()
        if not self.runt.isAdmin(gateiden=view.iden):
            mesg = 'You must be an admin of the view to detach.'
            raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        await view.detach()

    async def _methAddNodeEdits(self, edits):
        useriden = self.runt.user.iden
        viewiden = self.valu.get('iden')
        layriden = self.valu.get('layers')[0].get('iden')

        meta = {'user': useriden}

        # ensure the user may make *any* node edits
        self.runt.confirm(('node',), gateiden=layriden)
        await self.runt.view.core.reqView(viewiden).addNodeEdits(edits, meta)

    @stormfunc(readonly=True)
    async def _methGetFormcount(self):
        viewiden = self.valu.get('iden')
        self.runt.confirm(('view', 'read'), gateiden=viewiden)
        view = self.runt.view.core.getView(viewiden)

        return await view.getFormCounts()

    @stormfunc(readonly=True)
    async def _methGetTagCount(self, tagname, formname=None):
        tagname = await tostr(tagname)
        formname = await tostr(formname, noneok=True)

        viewiden = self.valu.get('iden')
        self.runt.confirm(('view', 'read'), gateiden=viewiden)
        view = self.runt.view.core.getView(viewiden)

        return await view.getTagCount(tagname, formname=formname)

    @stormfunc(readonly=True)
    async def _methGetPropCount(self, propname, valu=undef, cmpr='=', type=undef):
        propname = await tostr(propname)
        cmpr = await tostr(cmpr)

        mtyp = None if type is undef else await tostr(type)

        if valu is undef:
            valu = s_common.novalu
        else:
            valu = await tostor(valu)

        viewiden = self.valu.get('iden')
        self.runt.confirm(('view', 'read'), gateiden=viewiden)
        view = self.runt.view.core.getView(viewiden)

        return await view.getPropCount(propname, valu=valu, cmpr=cmpr, type=mtyp)

    @stormfunc(readonly=True)
    async def _methGetTagPropCount(self, tag, propname, form=None, valu=undef):
        tag = await tostr(tag)
        propname = await tostr(propname)
        form = await tostr(form, noneok=True)

        if valu is undef:
            valu = s_common.novalu
        else:
            valu = await tostor(valu)

        viewiden = self.valu.get('iden')
        self.runt.confirm(('view', 'read'), gateiden=viewiden)
        view = self.runt.view.core.getView(viewiden)

        return await view.getTagPropCount(form, tag, propname, valu=valu)

    @stormfunc(readonly=True)
    async def _methGetPropArrayCount(self, propname, valu=undef):
        propname = await tostr(propname)

        if valu is undef:
            valu = s_common.novalu
        else:
            valu = await tostor(valu)

        viewiden = self.valu.get('iden')
        self.runt.confirm(('view', 'read'), gateiden=viewiden)
        view = self.runt.view.core.getView(viewiden)

        return await view.getPropArrayCount(propname, valu=valu)

    @stormfunc(readonly=True)
    async def _methGetPropValues(self, propname, valu=undef, cmpr='=', limit=undef, type=undef):
        propname = await tostr(propname)
        cmpr = await tostr(cmpr)

        limit = None if limit is undef else await toint(limit)
        if limit is not None and limit < 1:
            mesg = f'getPropValues() limit must be >= 1, got: {limit}.'
            raise s_exc.BadArg(mesg=mesg)

        types = None if type is undef else (await tostr(type),)

        viewiden = self.valu.get('iden')
        self.runt.confirm(('view', 'read'), gateiden=viewiden)
        view = self.runt.view.core.getView(viewiden)

        if valu is undef:
            # without a value there is no comparator scan, so cmpr and the poly type filter do not
            # apply; only the limit is honoured (rather than silently ignored)
            if cmpr != '=' or types is not None:
                mesg = 'getPropValues() cmpr and type require a valu to be provided.'
                raise s_exc.BadArg(mesg=mesg)

            count = 0
            async for pval in view.iterPropValues(propname):
                yield pval

                count += 1
                if limit is not None and count >= limit:
                    return

            return

        if cmpr not in ('=', '^='):
            mesg = f'getPropValues() only supports the = and ^= comparators, not {cmpr}.'
            raise s_exc.BadArg(mesg=mesg)

        valu = await tostor(valu)

        async for _, pval in view.iterPropValuesWithCmpr(propname, cmpr, valu, types=types, limit=limit):
            yield pval

    @stormfunc(readonly=True)
    async def _methGetChildren(self):
        view = self._reqView()
        for child in view.children():
            yield View(self.runt, await child.pack(), path=self.path)

    @stormfunc(readonly=True)
    async def _methGetEdges(self, verb=None):
        verb = await toprim(verb)

        viewiden = self.valu.get('iden')
        self.runt.confirm(('view', 'read'), gateiden=viewiden)
        view = self.runt.view.core.getView(viewiden)

        if verb is not None:
            async for n1nid, _, n2nid in view.getEdges(verb=verb):
                yield (s_common.int64un(n1nid), verb, s_common.int64un(n2nid))
            return

        async for n1nid, vabrv, n2nid in view.getEdges(verb=verb):
            verb = self.runt.view.core.getAbrvIndx(vabrv)[0]
            yield (s_common.int64un(n1nid), verb, s_common.int64un(n2nid))

    @stormfunc(readonly=True)
    async def _methGetEdgeVerbs(self):
        viewiden = self.valu.get('iden')
        self.runt.confirm(('view', 'read'), gateiden=viewiden)
        view = self.runt.view.core.getView(viewiden)

        async for verb in view.getEdgeVerbs():
            yield verb

    @stormfunc(readonly=True)
    async def _methViewGet(self, name, defv=None):
        return self.valu.get(name, defv)

    def _reqView(self):
        return self.runt.view.core.reqView(self.valu.get('iden'))

    async def _methViewSet(self, name, valu):

        view = self._reqView()

        name = await tostr(name)

        if name in ('name', 'desc', 'parent'):
            if valu is undef:
                valu = None
            else:
                valu = await tostr(await toprim(valu), noneok=True)

            if name == 'parent' and valu is not None:
                self.runt.view.core.reqView(valu, mesg='The parent view must already exist.')
                self.runt.confirm(('view', 'read'), gateiden=valu)
                self.runt.confirm(('view', 'fork'), gateiden=valu)

        elif name == 'quorum':
            valu = await toprim(valu)

        elif name == 'protected':
            valu = await tobool(valu)

        elif name == 'layers':

            view = self._reqView()

            layers = await toprim(valu)
            layers = tuple(str(x) for x in layers)

            for layriden in layers:

                layr = self.runt.view.core.getLayer(layriden)
                if layr is None:
                    mesg = f'No layer with iden: {layriden}'
                    raise s_exc.NoSuchLayer(mesg=mesg)

                await self.runt.reqUserCanReadLayer(layr.iden)

            if not self.runt.isAdmin(gateiden=view.iden):
                mesg = 'User must be an admin of the view to set the layers.'
                raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

            await view.setLayers(layers)
            self.valu['layers'] = layers
            return

        else:
            mesg = f'View does not support setting: {name}'
            raise s_exc.BadOptValu(mesg=mesg)

        self.runt.confirm(('view', 'set', name), gateiden=view.iden)
        retn = await view.setViewInfo(name, valu)

        self.valu[name] = retn

        return retn

    @stormfunc(readonly=True)
    async def _methViewRepr(self):
        iden = self.valu.get('iden')
        name = self.valu.get('name', 'unnamed')
        creator = self.valu.get('creator')

        lines = [
            f'View: {iden} (name: {name})',
            f'  Creator: {creator}',
            '  Layers:',
        ]
        for layr in self.valu.get('layers', ()):
            layriden = layr.get('iden')
            readonly = layr.get('readonly')
            layrname = layr.get('name', 'unnamed')

            lines.append(f'    {layriden}: {layrname} readonly: {readonly}')

        return '\n'.join(lines)

    def value(self):
        return copy.deepcopy(self.valu)

    async def _methViewFork(self, name=None):

        useriden = self.runt.user.iden
        viewiden = self.valu.get('iden')

        self.runt.confirm(('view', 'read'), gateiden=viewiden)
        self.runt.confirm(('view', 'fork'), gateiden=viewiden)

        ldef = {'creator': self.runt.user.iden}
        vdef = {'creator': self.runt.user.iden}

        if name is not None:
            vdef['name'] = name

        view = self.runt.view.core.reqView(viewiden)

        newv = await view.fork(ldef=ldef, vdef=vdef)

        return View(self.runt, newv, path=self.path)

    async def _methViewInsertParentFork(self, name=None):
        useriden = self.runt.user.iden
        viewiden = self.valu.get('iden')

        name = await tostr(name, noneok=True)

        self.runt.reqAdmin(gateiden=viewiden)

        view = self.runt.view.core.reqView(viewiden)
        if not view.isafork():
            mesg = f'View ({viewiden}) is not a fork, cannot insert a new fork between it and parent.'
            raise s_exc.BadState(mesg=mesg)

        self.runt.confirm(('view', 'add'))
        self.runt.confirm(('view', 'read'), gateiden=view.parent.iden)
        self.runt.confirm(('view', 'fork'), gateiden=view.parent.iden)

        newv = await view.insertParentFork(useriden, name=name)

        return View(self.runt, newv, path=self.path)

    async def _methViewInsertChildFork(self, name=None):
        useriden = self.runt.user.iden
        viewiden = self.valu.get('iden')

        name = await tostr(name, noneok=True)

        self.runt.reqAdmin(gateiden=viewiden)

        self.runt.confirm(('view', 'add'))

        view = self.runt.view.core.reqView(viewiden)

        newv = await view.insertChildFork(useriden, name=name)

        return View(self.runt, newv, path=self.path)

    async def _methViewMerge(self, force=False):
        '''
        Merge a forked view back into its parent.
        '''
        view = self._reqView()
        view.reqNoParentQuorum()
        force = await tobool(force)
        return await view.merge(useriden=self.runt.user.iden, force=force)

    async def _methWipeLayer(self):
        '''
        Delete nodes and nodedata from the view's write layer.
        '''
        useriden = self.runt.user.iden
        viewiden = self.valu.get('iden')
        view = self.runt.view.core.getView(viewiden)
        await view.wipeLayer(useriden=useriden)

    async def _methSwapLayer(self):

        view = self._reqView()

        self.runt.reqAdmin(gateiden=view.iden)
        self.runt.confirm(('layer', 'del'), gateiden=view.layers[0].iden)

        await view.swapLayer()

    async def getMerges(self):
        view = self._reqView()
        async for merge in view.getMerges():
            yield merge

    async def getMergeRequestSummary(self):

        view = self._reqView()
        self.runt.confirm(('view', 'read'), gateiden=view.iden)

        merge = view.getMergeRequest()
        if merge is None:
            return None

        retn = {
            'merge': merge,
            'quorum': view.getParentQuorum(),
            'merging': view.merging,
            'votes': [vote async for vote in view.getMergeVotes()],
            'offset': view.wlyr.getEditIndx(),
        }
        return retn

    async def getMergeRequest(self):

        view = self._reqView()
        self.runt.confirm(('view', 'read'), gateiden=view.iden)

        return view.getMergeRequest()

    async def delMergeRequest(self):

        view = self._reqView()
        quorum = view.reqParentQuorum()

        if not self.runt.isAdmin(gateiden=view.iden):
            mesg = 'Deleting a merge request requires admin permissions on the view.'
            raise s_exc.AuthDeny(mesg=mesg)

        return await view.delMergeRequest()

    async def setMergeRequest(self, comment=None):

        view = self._reqView()
        quorum = view.reqParentQuorum()

        if not self.runt.isAdmin(gateiden=view.iden):
            mesg = 'Creating a merge request requires admin permissions on the view.'
            raise s_exc.AuthDeny(mesg=mesg)

        mreq = {'creator': self.runt.user.iden}

        if comment is not None:
            mreq['comment'] = await tostr(comment)

        return await view.setMergeRequest(mreq)

    async def setMergeComment(self, comment):
        view = self._reqView()
        quorum = view.reqParentQuorum()

        if not self.runt.isAdmin(gateiden=view.iden):
            mesg = 'Editing a merge request requires admin permissions on the view.'
            raise s_exc.AuthDeny(mesg=mesg)

        return await view.setMergeComment((await tostr(comment)))

    async def getMergingViews(self):
        view = self._reqView()
        self.runt.confirm(('view', 'read'), gateiden=view.iden)

        return await view.getMergingViews()

    async def setMergeVote(self, approved=True, comment=None):
        view = self._reqView()
        quorum = view.reqParentQuorum()

        reqroles = set(quorum.get('roles', ()))
        userroles = set(self.runt.user.info.get('roles', ()))

        if not reqroles & userroles:
            mesg = 'You are not a member of a role with voting privileges for this merge request.'
            raise s_exc.AuthDeny(mesg=mesg)

        view.reqValidVoter(self.runt.user.iden)

        vote = {'user': self.runt.user.iden, 'approved': await tobool(approved)}

        if comment is not None:
            vote['comment'] = await tostr(comment)

        return await view.setMergeVote(vote)

    async def setMergeVoteComment(self, comment):
        view = self._reqView()

        return await view.setMergeVoteComment(self.runt.user.iden, (await tostr(comment)))

    async def delMergeVote(self, useriden=None):
        view = self._reqView()
        quorum = view.reqParentQuorum()

        useriden = await tostr(useriden, noneok=True)

        if not self.runt.isAdmin() and useriden is not None:
            mesg = 'Only a global admin may delete a vote for another user.'
            raise s_exc.AuthDeny(mesg=mesg)

        if useriden is None:
            useriden = self.runt.user.iden

        return await view.delMergeVote(useriden)

@registry.registerLib
class LibTrigger(Lib):
    '''
    A Storm Library for interacting with Triggers in the Cortex.
    '''
    _storm_locals = (
        {'name': 'add', 'desc': 'Add a Trigger to the Cortex.',
         'type': {'type': 'function', '_funcname': '_methTriggerAdd',
                  'args': (
                      {'name': 'tdef', 'type': 'dict', 'desc': 'A Trigger definition.', },
                  ),
                  'returns': {'type': 'trigger', 'desc': 'The new trigger.', }}},
        {'name': 'del', 'desc': 'Delete a Trigger from the Cortex.',
         'type': {'type': 'function', '_funcname': '_methTriggerDel',
                  'args': (
                      {'name': 'prefix', 'type': 'str',
                       'desc': 'A prefix to match in order to identify a trigger to delete. '
                               'Only a single matching prefix will be deleted.', },
                  ),
                  'returns': {'type': 'str', 'desc': 'The iden of the deleted trigger which matched the prefix.', }}},
        {'name': 'list', 'desc': 'Get a list of Triggers in the current view or every view.',
         'type': {'type': 'function', '_funcname': '_methTriggerList',
                  'args': (
                      {'name': 'all', 'type': 'boolean', 'default': False,
                       'desc': 'Get a list of all the readable Triggers in every readable View.'},
                  ),
                  'returns': {'type': 'list',
                              'desc': 'A list of `trigger` objects the user is allowed to access.', }}},
        {'name': 'get', 'desc': 'Get a Trigger in the Cortex.',
         'type': {'type': 'function', '_funcname': '_methTriggerGet',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden of the Trigger to get.', },
                  ),
                  'returns': {'type': 'trigger', 'desc': 'The requested `trigger` object.', }}},
        {'name': 'mod', 'desc': 'Modify an existing Trigger in the Cortex.',
         'type': {'type': 'function', '_funcname': '_methTriggerMod',
                  'args': (
                      {'name': 'prefix', 'type': 'str',
                       'desc': 'A prefix to match in order to identify a trigger to modify. '
                               'Only a single matching prefix will be modified.'},
                      {'name': 'edits', 'type': 'dict',
                       'desc': 'A dictionary of properties and their values to update on the Trigger.'}
                  ),
                  'returns': {'type': 'str', 'desc': 'The iden of the modified Trigger', }}},
    )
    _storm_lib_path = ('trigger',)
    _storm_lib_perms = (
        {'perm': ('trigger',), 'gate': 'cortex',
         'desc': 'Controls all trigger permissions.'},
        {'perm': ('trigger', 'add'), 'gate': 'view',
         'desc': 'Controls adding triggers.'},
        {'perm': ('trigger', 'del'), 'gate': 'trigger',
         'desc': 'Controls deleting a trigger.'},
        {'perm': ('trigger', 'get'), 'gate': 'trigger',
         'desc': 'Controls listing/retrieving triggers.'},
        {'perm': ('trigger', 'set'), 'gate': 'trigger',
         'desc': 'Controls modifying any user editable property of a trigger.'},
        {'perm': ('trigger', 'set', 'user'), 'gate': 'cortex',
         'desc': 'Controls modifying the user property of any trigger.'},
        {'perm': ('trigger', 'set', 'doc'), 'gate': 'trigger',
         'desc': 'Controls modifying the doc property of a trigger.'},
        {'perm': ('trigger', 'set', 'name'), 'gate': 'trigger',
         'desc': 'Controls modifying the name property of a trigger.'},
        {'perm': ('trigger', 'set', 'async'), 'gate': 'trigger',
         'desc': 'Controls modifying the async property of a trigger.'},
        {'perm': ('trigger', 'set', 'storm'), 'gate': 'trigger',
         'desc': 'Controls modifying the storm property of a trigger.'},
        {'perm': ('trigger', 'set', 'enabled'), 'gate': 'trigger',
         'desc': 'Controls modifying the enabled property of a trigger.'},
    )

    def getObjLocals(self):
        return {
            'add': self._methTriggerAdd,
            'del': self._methTriggerDel,
            'list': self._methTriggerList,
            'get': self._methTriggerGet,
            'mod': self._methTriggerMod,
        }

    async def _matchIdens(self, prefix):
        '''
        Returns the iden that starts with prefix.  Prints out error and returns None if it doesn't match
        exactly one.
        '''
        prefix = await tostr(prefix)
        match = None
        for view in self.runt.view.core.listViews():
            if not allowed(('view', 'read'), gateiden=view.iden):
                continue

            trigs = await view.listTriggers()

            for iden, trig in trigs:
                if iden.startswith(prefix):
                    if match is not None:
                        mesg = 'Provided iden matches more than one trigger.'
                        raise s_exc.BadArg(mesg=mesg, iden=prefix)

                    if not allowed(('trigger', 'get'), gateiden=iden):
                        continue

                    match = trig

        if match is None:
            mesg = 'Provided iden does not match any valid authorized triggers.'
            raise s_exc.BadArg(mesg=mesg, iden=prefix)

        return match

    async def _methTriggerAdd(self, tdef):
        tdef = await toprim(tdef)

        useriden = self.runt.user.iden

        tdef['user'] = useriden
        tdef['creator'] = useriden

        viewiden = tdef.pop('view', None)
        if viewiden is None:
            viewiden = self.runt.view.iden

        tdef['view'] = viewiden

        cond = tdef.pop('condition', None)
        if cond is not None:
            tdef['cond'] = cond

        tag = tdef.pop('tag', None)
        if tag is not None:
            if tag[0] == '#':
                tdef['tag'] = tag[1:]
            else:
                tdef['tag'] = tag

        form = tdef.pop('form', None)
        if form is not None:
            tdef['form'] = form

        prop = tdef.pop('prop', None)
        if prop is not None:
            tdef['prop'] = prop

        verb = tdef.pop('verb', None)
        if verb is not None:
            tdef['verb'] = verb

        n2form = tdef.pop('n2form', None)
        if n2form is not None:
            tdef['n2form'] = n2form

        self.runt.confirm(('trigger', 'add'), gateiden=viewiden)
        tdef = await self.runt.view.core.reqView(viewiden).addTrigger(tdef)

        return Trigger(self.runt, tdef)

    async def _methTriggerDel(self, prefix):
        trig = await self._matchIdens(prefix)
        iden = trig.iden

        self.runt.confirm(('trigger', 'del'), gateiden=iden)
        await self.runt.view.core.reqView(trig.view.iden).delTrigger(iden)

        return iden

    async def _methTriggerMod(self, prefix, edits):
        trig = await self._matchIdens(prefix)
        iden = trig.iden
        edits = await toprim(edits)

        viewedit = edits.pop('view', None)
        viewiden = trig.view.iden
        for name in edits:
            if name == 'user':
                self.runt.confirm(('trigger', 'set', 'user'))
            else:
                self.runt.confirm(('trigger', 'set', name), gateiden=iden)

        if edits:
            trigview = self.runt.view.core.getView(viewiden)
            trigmods = await trigview.setTriggerInfo(iden, edits)

        if viewedit:
            trigmods = Trigger(self.runt, trig.tdef)
            await trigmods.setitem('view', viewedit)

        return iden

    @stormfunc(readonly=True)
    async def _methTriggerList(self, all=False):
        if all:
            views = self.runt.view.core.listViews()
        else:
            views = [self.runt.view]

        triggers = []
        for view in views:
            if not allowed(('view', 'read'), gateiden=view.iden):
                continue

            for iden, trig in await view.listTriggers():
                if not allowed(('trigger', 'get'), gateiden=iden):
                    continue
                triggers.append(Trigger(self.runt, trig.pack()))

        return triggers

    @stormfunc(readonly=True)
    async def _methTriggerGet(self, iden):
        iden = await tostr(iden)
        trigger = None
        try:
            # fast path to our current view
            trigger = await self.runt.view.getTrigger(iden)
        except s_exc.NoSuchIden:
            for view in self.runt.view.core.listViews():
                try:
                    trigger = await view.getTrigger(iden)
                except s_exc.NoSuchIden:
                    pass

        if trigger is None:
            raise s_exc.NoSuchIden(mesg='Trigger not found', iden=iden)

        self.runt.confirm(('trigger', 'get'), gateiden=iden)

        return Trigger(self.runt, trigger.pack())

@registry.registerType
class Trigger(Prim):
    '''
    Implements the Storm API for a Trigger.
    '''
    _storm_locals = (
        {'name': 'async', 'desc': 'Whether the Trigger runs asynchronously.', 'type': 'boolean'},
        {'name': 'cond', 'desc': 'The edit type which causes the Trigger to fire.', 'type': 'str'},
        {'name': 'created', 'desc': 'The timestamp when the Trigger was created.', 'type': 'int'},
        {'name': 'creator', 'desc': 'The iden of the user that created the Trigger.', 'type': 'str'},
        {'name': 'doc', 'desc': 'The description of the Trigger.', 'type': 'str'},
        {'name': 'enabled', 'desc': 'Whether the Trigger is enabled.', 'type': 'boolean'},
        {'name': 'form', 'desc': 'The form which causes the Trigger to fire.', 'type': 'str'},
        {'name': 'iden', 'desc': 'The Trigger iden.', 'type': 'str'},
        {'name': 'n2form', 'desc': 'The N2 form which causes the Trigger to fire.', 'type': 'str'},
        {'name': 'name', 'desc': 'The name of the Trigger.', 'type': 'str'},
        {'name': 'prop', 'desc': 'The prop which causes the Trigger to fire.', 'type': 'str'},
        {'name': 'storm', 'desc': 'The Storm query that the Trigger runs.', 'type': 'str'},
        {'name': 'tag', 'desc': 'The tag which causes the Trigger to fire.', 'type': 'str'},
        {'name': 'user', 'desc': 'The iden of the user the Trigger runs as.', 'type': 'str'},
        {'name': 'verb', 'desc': 'The edge verb which causes the Trigger to fire.', 'type': 'str'},
        {'name': 'view', 'desc': 'The iden of the view the Trigger runs in.', 'type': 'str'},
    )
    _storm_typename = 'trigger'
    _ismutable = False

    def __init__(self, runt, tdef):

        Prim.__init__(self, tdef)
        self.runt = runt

    def __hash__(self):
        return hash((self._storm_typename, self.valu.get('iden')))

    def value(self):
        return copy.deepcopy(self.valu)

    async def deref(self, name):
        name = await tostr(name)
        return self.valu.get(name)

    async def setitem(self, name, valu):
        viewiden = self.valu.get('view')
        trigiden = self.valu.get('iden')

        name = await tostr(name)
        if name in ('async', 'enabled'):
            valu = await tobool(valu)
        elif name in ('user', 'doc', 'name', 'storm', 'view'):
            valu = await tostr(valu)

        if name == 'view':
            return await self._move(valu)
        elif name == 'user':
            self.runt.confirm(('trigger', 'set', 'user'))
        else:
            self.runt.confirm(('trigger', 'set', name), gateiden=trigiden)

        view = self.runt.view.core.reqView(viewiden)
        await view.setTriggerInfo(trigiden, {name: valu})

        self.valu[name] = valu

        return self

    async def _move(self, viewiden):
        trigiden = self.valu.get('iden')
        view = self.runt.view.core.reqView(viewiden)

        trigview = self.valu.get('view')
        self.runt.confirm(('view', 'read'), gateiden=viewiden)
        self.runt.confirm(('trigger', 'add'), gateiden=viewiden)
        self.runt.confirm(('trigger', 'del'), gateiden=trigiden)

        useriden = self.runt.user.iden
        # self.valu is a packed def, so drop the runtime only fields it carries.
        tdef = {k: v for (k, v) in self.valu.items() if k in s_schemas.trigDefKeys}
        tdef['view'] = viewiden
        tdef['user'] = useriden
        tdef['creator'] = useriden

        try:
            s_schemas.reqValidTriggerDef(tdef)
            await self.runt.view.core.reqValidStorm(tdef['storm'])
        except (s_exc.SchemaViolation, s_exc.BadSyntax) as exc:
            raise s_exc.StormRuntimeError(mesg=f'Cannot move invalid trigger {trigiden}: {str(exc)}') from None

        await self.runt.view.core.reqView(trigview).delTrigger(trigiden)
        tdef = await view.addTrigger(tdef)

        self.valu = tdef


@registry.registerLib
class LibJsonStor(Lib):
    '''
    Implements cortex JSON storage.
    '''
    _storm_lib_path = ('jsonstor',)
    _storm_locals = (
        {'name': 'get', 'desc': 'Return a stored JSON object or object property.',
         'type': {'type': 'function', '_funcname': 'get',
                   'args': (
                        {'name': 'path', 'type': ['str', 'list'], 'desc': 'A path string or list of path parts.'},
                        {'name': 'prop', 'type': ['str', 'list'], 'desc': 'A property name or list of name parts.', 'default': None},
                    ),
                    'returns': {'type': 'prim', 'desc': 'The previously stored value or `(null)`.'}}},

        {'name': 'set', 'desc': 'Set a JSON object or object property.',
         'type': {'type': 'function', '_funcname': 'set',
                  'args': (
                       {'name': 'path', 'type': ['str', 'list'], 'desc': 'A path string or list of path elements.'},
                       {'name': 'valu', 'type': 'prim', 'desc': 'The value to set as the JSON object or object property.'},
                       {'name': 'prop', 'type': ['str', 'list'], 'desc': 'A property name or list of name parts.', 'default': None},
                   ),
                   'returns': {'type': 'boolean', 'desc': 'True if the set operation was successful.'}}},

        {'name': 'del', 'desc': 'Delete a stored JSON object or object.',
         'type': {'type': 'function', '_funcname': '_del',
                  'args': (
                       {'name': 'path', 'type': ['str', 'list'], 'desc': 'A path string or list of path parts.'},
                       {'name': 'prop', 'type': ['str', 'list'], 'desc': 'A property name or list of name parts.', 'default': None},
                   ),
                   'returns': {'type': 'boolean', 'desc': 'True if the del operation was successful.'}}},

        {'name': 'iter', 'desc': 'Yield (<path>, <valu>) tuples for the JSON objects.',
         'type': {'type': 'function', '_funcname': 'iter',
                  'args': (
                       {'name': 'path', 'type': ['str', 'list'], 'desc': 'A path string or list of path parts.', 'default': None},
                   ),
                   'returns': {'name': 'Yields', 'type': 'list', 'desc': '(<path>, <item>) tuples.'}}},
        {'name': 'cacheget',
         'desc': 'Retrieve data stored with cacheset() if it was stored more recently than the asof argument.',
         'type': {'type': 'function', '_funcname': 'cacheget',
                  'args': (
                      {'name': 'path', 'type': ['str', 'list'], 'desc': 'The base path to use for the cache key.', },
                      {'name': 'key', 'type': 'prim', 'desc': 'The value to use for the GUID cache key.', },
                      {'name': 'asof', 'type': 'time', 'default': 'now', 'desc': 'The max cache age.'},
                      {'name': 'envl', 'type': 'boolean', 'default': False, 'desc': 'Return the full cache envelope.'},
                  ),
                  'returns': {'type': 'prim', 'desc': 'The cached value (or envelope) or null.'}}},
        {'name': 'cacheset',
         'desc': 'Set cache data with an envelope that tracks time for cacheget() use.',
         'type': {'type': 'function', '_funcname': 'cacheset',
                  'args': (
                      {'name': 'path', 'type': ['str', 'list'], 'desc': 'The base path to use for the cache key.', },
                      {'name': 'key', 'type': 'prim', 'desc': 'The value to use for the GUID cache key.', },
                      {'name': 'valu', 'type': 'prim', 'desc': 'The data to store.', },
                  ),
                  'returns': {'type': 'dict', 'desc': 'The cached asof time and path.'}}},
        {'name': 'cachedel',
         'desc': 'Remove cached data set with cacheset.',
         'type': {'type': 'function', '_funcname': 'cachedel',
                  'args': (
                      {'name': 'path', 'type': ['str', 'list'], 'desc': 'The base path to use for the cache key.', },
                      {'name': 'key', 'type': 'prim', 'desc': 'The value to use for the GUID cache key.', },
                  ),
                  'returns': {'type': 'boolean', 'desc': 'True if the del operation was successful.'}}},
    )

    def addLibFuncs(self):
        self.locls.update({
            'get': self.get,
            'set': self.set,
            'has': self.has,
            'del': self._del,
            'iter': self.iter,
            'cacheget': self.cacheget,
            'cacheset': self.cacheset,
            'cachedel': self.cachedel,
        })

    @stormfunc(readonly=True)
    async def has(self, path):

        if not self.runt.isAdmin():
            mesg = '$lib.jsonstor.has() requires admin privileges.'
            raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        path = await toprim(path)
        if isinstance(path, str):
            path = tuple(path.split('/'))

        fullpath = ('cells', self.runt.view.core.iden) + path
        return await self.runt.view.core.hasJsonObj(fullpath)

    @stormfunc(readonly=True)
    async def get(self, path, prop=None):

        if not self.runt.isAdmin():
            mesg = '$lib.jsonstor.get() requires admin privileges.'
            raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        path = await toprim(path)
        prop = await toprim(prop)

        if isinstance(path, str):
            path = tuple(path.split('/'))

        fullpath = ('cells', self.runt.view.core.iden) + path

        if prop is None:
            return await self.runt.view.core.getJsonObj(fullpath)

        return await self.runt.view.core.getJsonObjProp(fullpath, prop=prop)

    async def set(self, path, valu, prop=None):

        if not self.runt.isAdmin():
            mesg = '$lib.jsonstor.set() requires admin privileges.'
            raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        path = await toprim(path)
        valu = await toprim(valu)
        prop = await toprim(prop)

        if isinstance(path, str):
            path = tuple(path.split('/'))

        fullpath = ('cells', self.runt.view.core.iden) + path

        if prop is None:
            await self.runt.view.core.setJsonObj(fullpath, valu)
            return True

        return await self.runt.view.core.setJsonObjProp(fullpath, prop, valu)

    async def _del(self, path, prop=None):

        if not self.runt.isAdmin():
            mesg = '$lib.jsonstor.del() requires admin privileges.'
            raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        path = await toprim(path)
        prop = await toprim(prop)

        if isinstance(path, str):
            path = tuple(path.split('/'))

        fullpath = ('cells', self.runt.view.core.iden) + path

        if prop is None:
            await self.runt.view.core.delJsonObj(fullpath)
            return True

        return await self.runt.view.core.delJsonObjProp(fullpath, prop=prop)

    @stormfunc(readonly=True)
    async def iter(self, path=None):

        if not self.runt.isAdmin():
            mesg = '$lib.jsonstor.iter() requires admin privileges.'
            raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        path = await toprim(path)

        fullpath = ('cells', self.runt.view.core.iden)
        if path is not None:
            if isinstance(path, str):
                path = tuple(path.split('/'))
            fullpath += path

        async for path, item in self.runt.view.core.getJsonObjs(fullpath):
            yield path, item

    @stormfunc(readonly=True)
    async def cacheget(self, path, key, asof='now', envl=False):

        if not self.runt.isAdmin():
            mesg = '$lib.jsonstor.cacheget() requires admin privileges.'
            raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        key = await toprim(key)
        path = await toprim(path)
        envl = await tobool(envl)

        if isinstance(path, str):
            path = tuple(path.split('/'))

        fullpath = ('cells', self.runt.view.core.iden) + path + (s_common.guid(key),)

        cachetick = await self.runt.view.core.getJsonObjProp(fullpath, prop='asof')
        if cachetick is None:
            return None

        timetype = self.runt.view.core.model.type('time')
        asoftick = (await timetype.norm(asof))[0]

        if cachetick >= asoftick:
            if envl:
                return await self.runt.view.core.getJsonObj(fullpath)
            return await self.runt.view.core.getJsonObjProp(fullpath, prop='data')

        return None

    async def cacheset(self, path, key, valu):

        if not self.runt.isAdmin():
            mesg = '$lib.jsonstor.cacheset() requires admin privileges.'
            raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        key = await toprim(key)
        path = await toprim(path)
        valu = await toprim(valu)

        if isinstance(path, str):
            path = tuple(path.split('/'))

        cachepath = path + (s_common.guid(key),)
        fullpath = ('cells', self.runt.view.core.iden) + cachepath

        now = s_common.now()

        envl = {
            'key': key,
            'asof': now,
            'data': valu,
        }

        await self.runt.view.core.setJsonObj(fullpath, envl)

        return {
            'asof': now,
            'path': cachepath,
        }

    async def cachedel(self, path, key):

        if not self.runt.isAdmin():
            mesg = '$lib.jsonstor.cachedel() requires admin privileges.'
            raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        key = await toprim(key)
        path = await toprim(path)

        if isinstance(path, str):
            path = tuple(path.split('/'))

        fullpath = ('cells', self.runt.view.core.iden) + path + (s_common.guid(key),)

        await self.runt.view.core.delJsonObj(fullpath)
        return True

@registry.registerLib
class LibCron(Lib):
    '''
    A Storm Library for interacting with Cron Jobs in the Cortex.
    '''
    _storm_locals = (
        {'name': 'at', 'desc': 'Add a non-recurring Cron Job to the Cortex.',
         'type': {'type': 'function', '_funcname': '_methCronAt',
                  'args': (
                      {'name': 'query', 'type': 'str', 'desc': 'Query for the Cron Job to execute.'},
                      {'name': '**kwargs', 'type': 'any', 'desc': 'Key-value parameters used to add the cron job.', },
                  ),
                  'returns': {'type': 'cronjob', 'desc': 'The new Cron Job.', }}},
        {'name': 'add', 'desc': 'Add a recurring Cron Job to the Cortex.',
         'type': {'type': 'function', '_funcname': '_methCronAdd',
                  'args': (
                      {'name': 'period', 'type': 'str', 'desc': 'The recurrence period for the Cron Job'},
                      {'name': 'query', 'type': 'str', 'desc': 'Query for the Cron Job to execute.'},
                      {'name': '**kwargs', 'type': 'any', 'desc': 'Key-value parameters used to add the cron job.', },
                  ),
                  'returns': {'type': 'cronjob', 'desc': 'The new Cron Job.', }}},
        {'name': 'del', 'desc': 'Delete a Cron Job from the Cortex.',
         'type': {'type': 'function', '_funcname': '_methCronDel',
                  'args': (
                      {'name': 'prefix', 'type': 'str',
                       'desc': 'A prefix to match in order to identify a cron job to delete. '
                               'Only a single matching prefix will be deleted.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'get', 'desc': 'Get a Cron Job in the Cortex.',
         'type': {'type': 'function', '_funcname': '_methCronGet',
                  'args': (
                      {'name': 'prefix', 'type': 'str',
                       'desc': 'A prefix to match in order to identify a cron job to get. '
                               'Only a single matching prefix will be retrieved.', },
                  ),
                  'returns': {'type': 'cronjob', 'desc': 'The requested cron job.', }}},
        {'name': 'mod', 'desc': 'Modify a Cron Job in the Cortex.',
         'type': {'type': 'function', '_funcname': '_methCronMod',
                  'args': (
                      {'name': 'prefix', 'type': 'str',
                       'desc': 'A prefix to match in order to identify a cron job to modify. '
                               'Only a single matching prefix will be modified.'},
                      {'name': 'edits', 'type': 'dict',
                       'desc': 'A dictionary of properties and their values to update on the Cron Job.'}
                  ),
                  'returns': {'type': 'str', 'desc': 'The iden of the Cron Job which was modified.'}}},
        {'name': 'list', 'desc': 'List Cron Jobs in the Cortex.',
         'type': {'type': 'function', '_funcname': '_methCronList',
                  'returns': {'type': 'list', 'desc': 'A list of `cronjob` objects.', }}},
    )
    _storm_lib_path = ('cron',)
    _storm_lib_perms = (
        {'perm': ('cron',), 'gate': 'cortex',
         'desc': 'Controls all cron permissions.'},
        {'perm': ('cron', 'add'), 'gate': 'view',
         'desc': 'Permits a user to create a cron job.'},
        {'perm': ('cron', 'del'), 'gate': 'cronjob',
         'desc': 'Permits a user to remove a cron job.'},
        {'perm': ('cron', 'kill'), 'gate': 'cronjob',
         'desc': 'Controls the ability to terminate a running cron job.'},
        {'perm': ('cron', 'get'), 'gate': 'cronjob',
         'desc': 'Permits a user to list cron jobs.'},
        {'perm': ('cron', 'set'), 'gate': 'cronjob',
         'desc': 'Permits a user to modify/move a cron job.'},
        {'perm': ('cron', 'set', 'user'), 'gate': 'cortex',
         'desc': 'Permits a user to modify the user property of a cron job.'},
    )

    def getObjLocals(self):
        return {
            'at': self._methCronAt,
            'add': self._methCronAdd,
            'del': self._methCronDel,
            'get': self._methCronGet,
            'mod': self._methCronMod,
            'list': self._methCronList,
        }

    async def _matchIdens(self, prefix, perm):
        '''
        Returns the cron that starts with prefix.  Prints out error and returns None if it doesn't match
        exactly one.
        '''
        prefix = await tostr(prefix)
        crons = await self.runt.view.core.listCronJobs()
        matchcron = None

        for cron in crons:
            iden = cron.get('iden')

            if iden.startswith(prefix) and allowed(perm, gateiden=iden):
                if matchcron is not None:
                    mesg = 'Provided iden matches more than one cron job.'
                    raise s_exc.BadArg(mesg=mesg, iden=prefix)
                matchcron = cron

        if matchcron is not None:
            return matchcron

        mesg = 'Provided iden does not match any valid authorized cron job.'
        raise s_exc.BadArg(mesg=mesg, iden=prefix)

    def _parseWeekday(self, val):
        ''' Try to match a day-of-week abbreviation, then try a day-of-week full name '''
        val = val.title()
        try:
            return list(calendar.day_abbr).index(val)
        except ValueError:
            try:
                return list(calendar.day_name).index(val)
            except ValueError:
                return None

    def _parseIncval(self, incval):
        ''' Parse a non-day increment value. Should be an integer or a comma-separated integer list. '''
        try:
            retn = [int(val) for val in incval.split(',')]
        except ValueError:
            return None

        return retn[0] if len(retn) == 1 else retn

    def _parseReq(self, requnit, reqval):
        ''' Parse a non-day fixed value '''
        assert reqval[0] != '='

        try:
            retn = []
            for val in reqval.split(','):
                if requnit == 'month':
                    if reqval[0].isdigit():
                        retn.append(int(reqval))  # must be a month (1-12)
                    else:
                        try:
                            retn.append(list(calendar.month_abbr).index(val.title()))
                        except ValueError:
                            retn.append(list(calendar.month_name).index(val.title()))
                else:
                    retn.append(int(val))
        except ValueError:
            return None

        return retn[0] if len(retn) == 1 else retn

    def _parseDay(self, optval):
        ''' Parse a --day argument '''
        isreq = not optval.startswith('+')
        if not isreq:
            optval = optval[1:]

        try:
            retnval = []
            unit = None
            for val in optval.split(','):
                if not val:
                    raise ValueError
                if val[-1].isdigit():
                    newunit = 'dayofmonth' if isreq else 'day'
                    if unit is None:
                        unit = newunit
                    elif newunit != unit:
                        raise ValueError
                    retnval.append(int(val))
                else:
                    newunit = 'dayofweek'
                    if unit is None:
                        unit = newunit
                    elif newunit != unit:
                        raise ValueError

                    weekday = self._parseWeekday(val)
                    if weekday is None:
                        raise ValueError
                    retnval.append(weekday)
            if len(retnval) == 0:
                raise ValueError
        except ValueError:
            return None, None
        if len(retnval) == 1:
            retnval = retnval[0]
        return unit, retnval

    def _parseAlias(self, opts):
        retn = {}

        hourly = opts.get('hourly')
        if hourly is not None:
            retn['hour'] = '+1'
            retn['minute'] = str(int(hourly))
            return retn

        daily = opts.get('daily')
        if daily is not None:
            fields = time.strptime(daily, '%H:%M')
            retn['day'] = '+1'
            retn['hour'] = str(fields.tm_hour)
            retn['minute'] = str(fields.tm_min)
            return retn

        monthly = opts.get('monthly')
        if monthly is not None:
            day, rest = monthly.split(':', 1)
            fields = time.strptime(rest, '%H:%M')
            retn['month'] = '+1'
            retn['day'] = day
            retn['hour'] = str(fields.tm_hour)
            retn['minute'] = str(fields.tm_min)
            return retn

        yearly = opts.get('yearly')
        if yearly is not None:
            fields = yearly.split(':')
            if len(fields) != 4:
                raise ValueError(f'Failed to parse parameter {yearly}')
            retn['year'] = '+1'
            retn['month'], retn['day'], retn['hour'], retn['minute'] = fields
            return retn

        return None

    def _parseTimePart(self, timepart):
        reqs = {}
        if ':' in timepart:
            h, m = timepart.split(':')
            if h:
                try:
                    reqs['hour'] = int(h)
                except ValueError:
                    mesg = f'Invalid hour value: {h}'
                    raise s_exc.BadTime(mesg=mesg)
            if m:
                try:
                    if ',' in m:
                        reqs['minute'] = [int(v) for v in m.split(',')]
                    else:
                        reqs['minute'] = int(m)
                except ValueError:
                    mesg = f'Invalid minute value: {m}'
                    raise s_exc.BadTime(mesg=mesg)
        else:
            try:
                reqs['hour'] = int(timepart)
            except ValueError:
                mesg = f'Invalid hour value: {timepart}'
                raise s_exc.BadTime(mesg=mesg)

        return reqs

    def _validateFields(self, reqs):
        for field, fieldname in (
            ('hour', 'hour'),
            ('minute', 'minute'),
            ('dayofmonth', 'day of month'),
            ('month', 'month'),
        ):
            if field not in reqs:
                continue
            timeunit = s_agenda.TimeUnit.fromString(field)
            minval, maxval = s_agenda._UnitBounds[timeunit][0]
            vals = reqs[field]
            if not isinstance(vals, (list, tuple)):
                vals = (vals,)
            for v in vals:
                if not (minval <= v <= maxval):
                    mesg = f'Invalid {fieldname} value: {v} (must be {minval}-{maxval})'
                    raise s_exc.BadConfValu(mesg=mesg)

    def _parsePeriodYearly(self, text):
        reqs = []

        vals = None

        if '/' in text:
            _, vals = text.split('/', 1)
            for dtstr in vals.split(','):
                req = {'month': 1, 'dayofmonth': 1, 'hour': 0, 'minute': 0}
                parts = dtstr.split('@')

                dmstr = parts[0]
                if '@' in dtstr:
                    tstr = parts[1]
                    req.update(self._parseTimePart(tstr))

                try:
                    mstr, dstr = dmstr.split('-')
                    req['month'] = int(mstr)
                    req['dayofmonth'] = int(dstr)
                except ValueError:
                    mesg = f'Invalid month-day value for yearly period: {dtstr}'
                    raise s_exc.BadTime(mesg=mesg)
                self._validateFields(req)

                reqs.append(req)
        elif '@' in text:
            _, tstr = text.split('@', 1)
            reqs = {'month': 1, 'dayofmonth': 1, 'hour': 0, 'minute': 0}
            reqs.update(self._parseTimePart(tstr))
            self._validateFields(reqs)
        else:
            reqs = {'month': 1, 'dayofmonth': 1, 'hour': 0, 'minute': 0}

        return reqs, 'year', 1

    def _parsePeriod(self, text):
        '''
        Parse a period string into requirements, increment unit, and increment values.
        '''
        reqs = {}
        incunit = None
        incvals = None

        parts = text.split('@', 1)
        base = parts[0]

        if '/' in base:
            period, vals = base.split('/', 1)
        else:
            period = base
            vals = None

        period = period.lower()
        if period == 'yearly':
            return self._parsePeriodYearly(text)

        timepart = parts[1] if len(parts) > 1 else None

        if period == 'minutely' and timepart is not None:
            mesg = 'Minutely period does not support a time of day'
            raise s_exc.BadConfValu(mesg=mesg)

        if timepart:
            reqs.update(self._parseTimePart(timepart))

        if period == 'minutely':
            incunit = 'minute'
            if vals:
                incvals = self._parseIncval(vals)
                if incvals is None:
                    mesg = f'Invalid increment value for minutely period: {vals}'
                    raise s_exc.BadTime(mesg=mesg)
            else:
                incvals = 1

        elif period == 'hourly':
            if timepart is None:
                mesg = 'Hourly period requires explicit minute'
                raise s_exc.BadTime(mesg=mesg)
            incunit = 'hour'
            reqs.setdefault('minute', 0)
            if vals:
                incvals = self._parseIncval(vals)
                if incvals is None:
                    mesg = f'Invalid increment value for hourly period: {vals}'
                    raise s_exc.BadTime(mesg=mesg)
            else:
                incvals = 1
            if 'hour' in reqs:
                if reqs.get('hour') == 0:
                    reqs.pop('hour', None)
                else:
                    mesg = 'Cannot specify hour for hourly period'
                    raise s_exc.BadConfValu(mesg=mesg)

        elif period == 'daily':
            incunit = 'day'
            reqs.setdefault('hour', 0)
            reqs.setdefault('minute', 0)
            if vals:
                incvals = self._parseIncval(vals)
                if incvals is None:
                    mesg = f'Invalid increment value for daily period: {vals}'
                    raise s_exc.BadTime(mesg=mesg)
            else:
                incvals = 1

        elif period == 'weekly':
            incunit = 'dayofweek'
            reqs.setdefault('hour', 0)
            reqs.setdefault('minute', 0)
            if vals:
                days = []
                for v in vals.split(','):
                    d = self._parseWeekday(v)
                    if d is None:
                        mesg = f'Invalid weekday: {v}'
                        raise s_exc.BadConfValu(mesg=mesg)
                    days.append(d)
                incvals = days
            else:
                incvals = 0

        elif period == 'monthly':
            incunit = 'month'
            reqs.setdefault('hour', 0)
            reqs.setdefault('minute', 0)
            if vals:
                try:
                    reqs['dayofmonth'] = [int(v) for v in vals.split(',')]
                except ValueError:
                    mesg = f'Invalid day of month value in monthly period: {vals}'
                    raise s_exc.BadTime(mesg=mesg)
            else:
                reqs['dayofmonth'] = 1
            incvals = 1

        else:
            mesg = f'Unknown period: {period}'
            raise s_exc.BadConfValu(mesg=mesg)

        self._validateFields(reqs)

        return reqs, incunit, incvals

    async def _methCronAdd(self, period, query, **kwargs):
        incunit = None
        incval = None
        reqdict = {}
        affinity = kwargs.get('affinity')
        if affinity is not None:
            affinity = await tostr(affinity)

        valinfo = {  # unit: (minval, next largest unit)
            'month': (1, 'year'),
            'dayofmonth': (1, 'month'),
            'hour': (0, 'day'),
            'minute': (0, 'hour'),
        }

        query = await tostr(query)

        loglevel = kwargs.get('loglevel', 'WARNING')

        try:
            reqdict, incunit, incval = self._parsePeriod(period)
        except (s_exc.BadTime, s_exc.BadConfValu) as e:
            mesg = f'Failed to parse period: {e.get("mesg")}'
            raise s_exc.StormRuntimeError(mesg=mesg) from None

        cdef = {'storm': query,
                'reqs': reqdict,
                'affinity': affinity,
                'incunit': incunit,
                'incvals': incval,
                'user': self.runt.user.iden,
                'creator': self.runt.user.iden,
                'loglevel': loglevel
                }

        iden = kwargs.get('iden')
        if iden:
            cdef['iden'] = iden

        if (view := kwargs.get('view')) is not None:
            if isinstance(view, View):
                view = await view.deref('iden')
            else:
                view = await tostr(view)
        else:
            view = self.runt.view.iden
        cdef['view'] = view

        for argname in ('name', 'doc'):
            if (valu := kwargs.get(argname)) is not None:
                cdef[argname] = await tostr(valu)

        self.runt.confirm(('cron', 'add'), gateiden=view)
        cdef = await self.runt.view.core.addCronJob(cdef)

        return CronJob(self.runt, cdef, path=self.path)

    async def _methCronAt(self, query, **kwargs):
        tslist = []
        now = time.time()

        query = await tostr(query)

        loglevel = kwargs.get('loglevel', 'WARNING')

        affinity = kwargs.get('affinity')
        if affinity is not None:
            affinity = await tostr(affinity)

        for optname in ('day', 'hour', 'minute'):
            opts = kwargs.get(optname)

            if not opts:
                continue

            for optval in opts.split(','):
                try:
                    arg = f'{optval} {optname}'
                    ts = now + s_time.delta(arg) / 1000000.0
                    tslist.append(ts)
                except (ValueError, s_exc.BadTypeValu):
                    mesg = f'Trouble parsing "{arg}"'
                    raise s_exc.StormRuntimeError(mesg=mesg, kwargs=kwargs)

        dts = kwargs.get('dt')
        if dts:
            for dt in dts.split(','):
                try:
                    ts = s_time.parse(dt) / 1000000.0
                    tslist.append(ts)
                except (ValueError, s_exc.BadTypeValu):
                    mesg = f'Trouble parsing "{dt}"'
                    raise s_exc.StormRuntimeError(mesg=mesg, kwargs=kwargs)

        def _ts_to_reqdict(ts):
            dt = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)
            return {
                'minute': dt.minute,
                'hour': dt.hour,
                'dayofmonth': dt.day,
                'month': dt.month,
                'year': dt.year
            }

        atnow = kwargs.get('now')

        if not tslist and not atnow:
            mesg = 'At least one requirement must be provided'
            raise s_exc.BadArg(mesg=mesg, kwargs=kwargs)

        reqdicts = [_ts_to_reqdict(ts) for ts in tslist]

        if atnow:
            reqdicts.append({'now': True})

        cdef = {'storm': query,
                'loglevel': loglevel,
                'reqs': reqdicts,
                'incunit': None,
                'incvals': None,
                'user': self.runt.user.iden,
                'affinity': affinity,
                'creator': self.runt.user.iden
                }

        iden = kwargs.get('iden')
        if iden:
            cdef['iden'] = iden

        if (view := kwargs.get('view')) is not None:
            if isinstance(view, View):
                view = await view.deref('iden')
            else:
                view = await tostr(view)
        else:
            view = self.runt.view.iden
        cdef['view'] = view

        for argname in ('name', 'doc'):
            if (valu := kwargs.get(argname)) is not None:
                cdef[argname] = await tostr(valu)

        self.runt.confirm(('cron', 'add'), gateiden=view)
        cdef = await self.runt.view.core.addCronJob(cdef)

        return CronJob(self.runt, cdef, path=self.path)

    async def _methCronDel(self, prefix):
        cron = await self._matchIdens(prefix, ('cron', 'del'))
        iden = cron['iden']

        return await self.runt.view.core.delCronJob(iden)

    async def _methCronMod(self, prefix, edits):
        cdef = await self._matchIdens(prefix, ('cron', 'set'))
        iden = cdef['iden']
        edits = await toprim(edits)

        if 'user' in edits:
            # this permission must be granted cortex wide to prevent abuse...
            self.runt.confirm(('cron', 'set', 'user'))

        if (period := edits.pop('period', None)) is not None:
            try:
                reqs, incunit, incvals = self._parsePeriod(period)
                edits['reqs'] = reqs
                edits['incunit'] = incunit
                edits['incvals'] = incvals

            except (s_exc.BadTime, s_exc.BadConfValu) as e:
                mesg = f'Failed to parse period: {e.get("mesg")}'
                raise s_exc.StormRuntimeError(mesg=mesg) from None

        return await self.runt.view.core.editCronJob(iden, edits)

    @stormfunc(readonly=True)
    async def _methCronList(self):
        self.runt.confirm(('cron', 'get'))
        defs = await self.runt.view.core.listCronJobs()

        retn = []
        for cdef in defs:
            viewiden = cdef.get('view')
            if self.runt.allowed(('view', 'read'), gateiden=viewiden):
                retn.append(CronJob(self.runt, cdef, path=self.path))
        return retn

    @stormfunc(readonly=True)
    async def _methCronGet(self, prefix):
        cdef = await self._matchIdens(prefix, ('cron', 'get'))

        return CronJob(self.runt, cdef, path=self.path)

@registry.registerType
class CronJob(Prim):
    '''
    Implements the Storm api for a cronjob instance.
    '''
    _storm_locals = (
        {'name': 'completed', 'desc': 'True if a non-recurring Cron Job has completed.', 'type': 'boolean'},
        {'name': 'creator', 'desc': 'The iden of the user that created the Cron Job.', 'type': 'str'},
        {'name': 'created', 'desc': 'The timestamp when the Cron Job was created.', 'type': 'int'},
        {'name': 'doc', 'desc': 'The description of the Cron Job.', 'type': 'str'},
        {'name': 'enabled', 'desc': 'Whether the Cron Job is enabled.', 'type': 'boolean'},
        {'name': 'iden', 'desc': 'The iden of the Cron Job.', 'type': 'str'},
        {'name': 'name', 'desc': 'The name of the Cron Job.', 'type': 'str'},
        {'name': 'storm', 'desc': 'The Storm query the Cron Job runs.', 'type': 'str'},
        {'name': 'view', 'desc': 'The iden of the view the Cron Job runs in.', 'type': 'str'},
        {'name': 'user', 'desc': 'The iden of the user the Cron Job runs as.', 'type': 'str'},
        {'name': 'kill', 'desc': 'If the job is currently running, terminate the task.',
         'type': {'type': 'function', '_funcname': '_methCronJobKill',
                  'returns': {'type': 'boolean', 'desc': 'A boolean value which is true if the task was terminated.'}}},

        {'name': 'pprint', 'desc': 'Get a dictionary containing user friendly strings for printing the CronJob.',
         'type': {'type': 'function', '_funcname': '_methCronJobPprint',
                  'returns':
                      {'type': 'dict',
                       'desc': 'A dictionary containing structured data about a cronjob for display purposes.'}}},
    )
    _storm_typename = 'cronjob'
    _ismutable = False

    def __init__(self, runt, cdef, path=None):
        Prim.__init__(self, cdef, path=path)
        self.runt = runt
        self.locls.update(self.getObjLocals())

    def __hash__(self):
        return hash((self._storm_typename, self.valu.get('iden')))

    def getObjLocals(self):
        return {
            'kill': self._methCronJobKill,
            'pprint': self._methCronJobPprint,
        }

    async def _methCronJobKill(self):
        iden = self.valu.get('iden')
        self.runt.confirm(('cron', 'kill'), gateiden=iden)
        return await self.runt.view.core.killCronTask(iden)

    async def setitem(self, name, valu):
        name = await tostr(name)
        valu = await toprim(valu)
        iden = self.valu.get('iden')

        if name == 'user':
            # this permission must be granted cortex wide
            # to prevent abuse...
            self.runt.confirm(('cron', 'set', 'user'))
        else:
            self.runt.confirm(('cron', 'set', name), gateiden=iden)

        self.valu = await self.runt.view.core.editCronJob(iden, {name: valu})

        return self

    @stormfunc(readonly=True)
    async def _derefGet(self, name):
        name = await tostr(name)

        if name == 'completed':
            return not bool(self.valu.get('recs'))

        return copy.deepcopy(self.valu.get(name))

    def value(self):
        return copy.deepcopy(self.valu)

    @staticmethod
    def _formatTimestamp(ts):
        return datetime.datetime.fromtimestamp(ts / s_time.onesec, datetime.UTC).strftime('%Y-%m-%dT%H:%M')

    @stormfunc(readonly=True)
    async def _methCronJobPprint(self):
        user = self.valu.get('username')
        creator = self.valu.get('creatorname')

        view = self.valu.get('view')
        if not view:
            view = self.runt.view.core.view.iden

        laststart = self.valu.get('laststarttime')
        lastend = self.valu.get('lastfinishtime')
        result = self.valu.get('lastresult')
        iden = self.valu.get('iden')

        job = {
            'iden': iden,
            'idenshort': iden[:8] + '..',
            'user': user or '<None>',
            'creator': creator or '<None>',
            'view': view,
            'viewshort': view[:8] + '..',
            'storm': self.valu.get('storm') or '<missing>',
            'affinity': self.valu.get('affinity') or '(null)',
            'isrecur': 'Y' if self.valu.get('recur') else 'N',
            'isrunning': 'Y' if self.valu.get('isrunning') else 'N',
            'enabled': 'Y' if self.valu.get('enabled', True) else 'N',
            'startcount': self.valu.get('startcount') or 0,
            'errcount': self.valu.get('errcount') or 0,
            'laststart': 'Never' if laststart is None else self._formatTimestamp(laststart),
            'lastend': 'Never' if lastend is None else self._formatTimestamp(lastend),
            'lastresult': self.valu.get('lastresult') or '<None>',
            'lasterrs': self.valu.get('lasterrs') or [],
            'iserr': 'X' if result is not None and not result.startswith('finished successfully') else ' ',
            'recs': []
        }

        for reqdict, incunit, incval in self.valu.get('recs', []):
            job['recs'].append({
                'reqdict': reqdict or '<None>',
                'incunit': incunit or '<None>',
                'incval': incval or '<None>'
            })

        return job

# These will go away once we have value objects in storm runtime
async def toprim(valu, path=None, use_list=False):

    if isinstance(valu, (str, int, bool, float, bytes, types.AsyncGeneratorType, types.GeneratorType)) or valu is None:
        return valu

    if isinstance(valu, (tuple, list)):
        retn = []
        for v in valu:
            try:
                retn.append(await toprim(v, use_list=use_list))
            except s_exc.NoSuchType:
                pass

        if not use_list:
            return tuple(retn)
        return retn

    if isinstance(valu, dict):
        retn = {}
        for k, v in valu.items():
            try:
                retn[k] = await toprim(v, use_list=use_list)
            except s_exc.NoSuchType:
                pass
        return retn

    if isinstance(valu, Number):
        return float(valu.value())

    if isinstance(valu, (Dict, List)):
        return await valu.value(use_list=use_list)

    if isinstance(valu, Prim):
        return await s_coro.ornot(valu.value)

    if isinstance(valu, s_node.Node):
        return valu.ndef[1]

    mesg = 'Unable to convert object to Storm primitive.'
    raise s_exc.NoSuchType(mesg=mesg, name=valu.__class__.__name__)

# Canonical data model type names for the base python primitive types. Used to
# give a bare scalar value a model type when wrapping it as a typed Valu.
_modlbasetypes = {
    bool: 'bool',
    int: 'int',
    str: 'str',
    float: 'hugenum',
    decimal.Decimal: 'hugenum',
}

def modlBaseType(valu):
    '''
    Return the canonical data model type name for a base python primitive value,
    or None if the value has no canonical base model type.
    '''
    return _modlbasetypes.get(type(valu))

def toValu(valu):
    '''
    Wrap a base python scalar value (or a scalar storm primitive) into a typed
    Valu carrying its canonical model type name. Values that have no canonical
    base model type (bytes, containers, nodes, libs, existing Valu, etc.) are
    returned unchanged.
    '''
    if isinstance(valu, Number):
        return Valu((('hugenum', valu.value()), None))

    name = _modlbasetypes.get(type(valu))
    if name is not None:
        return Valu(((name, valu), None))

    return valu

def fromprim(valu, path=None, basetypes=True):

    if valu is None:
        return valu

    if basetypes:

        if isinstance(valu, str):
            return Str(valu, path=path)

    if isinstance(valu, s_node.NodeBase):
        return Node(valu, path=path)

    if isinstance(valu, s_node.Path):
        return Path(valu, path=path)

    if isinstance(valu, tuple):
        return List(list(valu), path=path)

    if isinstance(valu, list):
        return List(valu, path=path)

    if isinstance(valu, dict):
        return Dict(valu, path=path)

    if isinstance(valu, bytes):
        return Bytes(valu, path=path)

    if isinstance(valu, bool):
        return Bool(valu, path=path)

    if isinstance(valu, (float, decimal.Decimal)):
        return Number(valu, path=path)

    if isinstance(valu, StormType):
        return valu

    if basetypes:
        ptyp = valu.__class__.__name__
        mesg = f'Unable to convert python primitive to StormType ( {ptyp} )'
        raise s_exc.NoSuchType(mesg=mesg, python_type=ptyp)

    return valu

async def tostor(valu, packsafe=False, nidnorm=False):

    if not packsafe:
        if isinstance(valu, (s_node.Node, Valu, Query, Number, Undef)):
            return valu

        if isinstance(valu, Node):
            return valu.valu

    elif isinstance(valu, Number):
        return str(valu)

    if nidnorm and isinstance(valu, Valu):
        runt = s_scope.get('runt')
        tobj = runt.model.reqType(valu.valu[0])
        styp = runt.view.wlyr.stortypes[tobj.stortype]
        return styp.nidNorm(valu.valu[1])

    if isinstance(valu, (tuple, list)):
        retn = []
        for v in valu:
            try:
                retn.append(await tostor(v, packsafe=packsafe, nidnorm=nidnorm))
            except s_exc.NoSuchType:
                pass
        return tuple(retn)

    if isinstance(valu, List):
        retn = []
        for v in valu.valu:
            try:
                retn.append(await tostor(v, packsafe=packsafe, nidnorm=nidnorm))
            except s_exc.NoSuchType:
                pass
        return tuple(retn)

    if isinstance(valu, dict):
        retn = {}
        for k, v in valu.items():
            try:
                retn[k] = await tostor(v, packsafe=packsafe, nidnorm=nidnorm)
            except s_exc.NoSuchType:
                pass
        return retn

    if isinstance(valu, Dict):
        retn = {}
        for k, v in valu.valu.items():
            try:
                retn[k] = await tostor(v, packsafe=packsafe, nidnorm=nidnorm)
            except s_exc.NoSuchType:
                pass
        return retn

    return await toprim(valu)

async def tocmprvalu(valu):

    if isinstance(valu, (str, int, bool, float, bytes, types.AsyncGeneratorType, types.GeneratorType, Number)) or valu is None:
        return valu

    if isinstance(valu, (tuple, list)):
        retn = []
        for v in valu:
            retn.append(await tocmprvalu(v))
        return tuple(retn)

    if isinstance(valu, dict):
        retn = {}
        for k, v in valu.items():
            retn[k] = await tocmprvalu(v)
        return retn

    if isinstance(valu, Prim):
        return await s_coro.ornot(valu.value)

    if isinstance(valu, s_node.Node):
        return valu.ndef[1]

    return valu

def ismutable(valu):
    if isinstance(valu, StormType):
        return valu.ismutable()

    # N.B. In Python, tuple is immutable, but in Storm, gets converted in toprim to a storm List
    return isinstance(valu, (set, dict, list, s_node.Path))

async def tostr(valu, noneok=False):

    if noneok and valu is None:
        return None

    try:
        if isinstance(valu, bytes):
            return valu.decode('utf8')

        if isinstance(valu, s_node.Node):
            return valu.repr()

        return str(valu)
    except Exception as e:
        mesg = f'Failed to make a string from {s_common.trimText(repr(valu))}.'
        raise s_exc.BadCast(mesg=mesg) from e

async def tobool(valu, noneok=False):

    if noneok and valu is None:
        return None

    if isinstance(valu, Prim):
        return await valu.bool()

    try:
        return bool(valu)
    except Exception:
        mesg = f'Failed to make a boolean from {s_common.trimText(repr(valu))}.'
        raise s_exc.BadCast(mesg=mesg)

async def tonumber(valu, noneok=False):

    if noneok and valu is None:
        return None

    if isinstance(valu, Number):
        return valu

    if isinstance(valu, Valu):
        # a typed value coerces like its underlying value, except hugenum types
        # whose normalized value is a formatted string rather than a decimal
        runt = s_scope.get('runt')
        tobj = runt.model.reqType(valu.valu[0])

        if tobj.stortype == runt.model.reqType('hugenum').stortype:
            return Number(valu.valu[1])

        return await tonumber(valu.valu[1], noneok=noneok)

    if isinstance(valu, (float, decimal.Decimal)) or (isinstance(valu, str) and '.' in valu):
        return Number(valu)

    return await toint(valu, noneok=noneok)

async def toint(valu, noneok=False):

    if noneok and valu is None:
        return None

    if isinstance(valu, str):
        try:
            return int(valu, 0)
        except ValueError as e:
            mesg = f'Failed to make an integer from {s_common.trimText(repr(valu))}.'
            raise s_exc.BadCast(mesg=mesg) from e

    try:
        return int(valu)
    except Exception as e:
        mesg = f'Failed to make an integer from {s_common.trimText(repr(valu))}.'
        raise s_exc.BadCast(mesg=mesg) from e

async def tofloat(valu, noneok=False):

    if noneok and valu is None:
        return None

    try:
        return float(valu)
    except OverflowError as e:
        mesg = f'Failed to make a float from {s_common.trimText(repr(valu))}.'
        raise s_exc.BadCast(mesg=mesg) from e
    except (TypeError, ValueError):
        pass

    try:
        return float(await tostr(valu))
    except (s_exc.BadCast, ValueError) as e:
        mesg = f'Failed to make a float from {s_common.trimText(repr(valu))}.'
        raise s_exc.BadCast(mesg=mesg) from e

async def toiter(valu, noneok=False):

    if noneok and valu is None:
        return

    if isinstance(valu, Prim):
        async with contextlib.aclosing(valu.iter()) as agen:
            async for item in agen:
                yield item
        return

    try:
        async with contextlib.aclosing(s_coro.agen(valu)) as agen:
            async for item in agen:
                yield item
    except TypeError as e:
        mesg = f'Value is not iterable: {s_common.trimText(repr(valu))}'
        raise s_exc.StormRuntimeError(mesg=mesg) from e

async def torepr(valu, usestr=False):
    if hasattr(valu, 'stormrepr') and callable(valu.stormrepr):
        return await valu.stormrepr()

    if isinstance(valu, bool):
        return str(valu).lower()

    if valu is None:
        return 'null'

    if usestr:
        return str(valu)
    return repr(valu)

async def tonidbyts(valu):
    if isinstance(valu, int):
        return s_common.int64en(valu)

    if isinstance(valu, str):
        try:
            valu = s_common.uhex(valu)
        except Exception:
            raise s_exc.BadArg(mesg=f'Invalid nid value: {s_common.trimText(repr(valu))}')

    if isinstance(valu, bytes):
        if len(valu) == 8:
            return valu

    elif isinstance(valu, Node):
        return valu.valu.nid

    elif isinstance(valu, s_node.Node):
        return valu.nid

    raise s_exc.BadArg(mesg=f'Invalid nid value: {s_common.trimText(repr(valu))}')

async def totype(valu, basetypes=False) -> str:
    '''
    Convert a value to its Storm type string.

    Args:
        valu: The object to check.
        basetypes (bool): If True, return the base Python class name as a fallback.

    Returns:
        str: The type name.

    Raises:
        StormRuntimeError: If the valu does not resolve to a known type and basetypes=False.
    '''
    if valu is undef:
        return 'undef'

    if valu is None:
        return 'null'

    if isinstance(valu, bool):
        return 'boolean'

    if isinstance(valu, int):
        return 'int'

    if isinstance(valu, (types.AsyncGeneratorType, types.GeneratorType)):
        return 'generator'

    if isinstance(valu, (types.FunctionType, types.MethodType)):
        return 'function'

    # This may raise s_exc.NoSuchType
    fp = fromprim(valu, basetypes=not basetypes)

    if isinstance(fp, StormType):
        return fp._storm_typename

    return valu.__class__.__name__

async def stormcopy(item):
    if item is None:
        return None

    if isinstance(item, (int, str, bool, float, bytes, decimal.Decimal, s_node.NodeBase)):
        return item

    try:
        if not isinstance(item, StormType):
            item = fromprim(item)
    except s_exc.NoSuchType:
        mesg = 'Type does not have a Storm primitive and cannot be copied.'
        raise s_exc.BadArg(mesg=mesg) from None

    try:
        return await item._storm_copy()
    except s_exc.BadArg:
        mesg = 'Nested type does not support being copied!'
        raise s_exc.BadArg(mesg=mesg) from None

async def typeerr(name, reqt):
    if not isinstance(name, reqt):
        styp = await totype(name, basetypes=True)

        reqtname = str(reqt)
        if (clsname := getattr(reqt, '__name__')):
            reqtname = clsname

        mesg = f"Expected value of type '{reqtname}', got '{styp}' with value {name}."
        return s_exc.StormRuntimeError(mesg=mesg, name=name, type=styp)
