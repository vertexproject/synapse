'''
This contains the core test helper code used in Synapse.

This gives the opportunity for third-party users of Synapse to test their
code using some of the same helpers used to test Synapse.

The core class, synapse.tests.utils.SynTest is a subclass of
unittest.IsolatedAsyncioTestCase, with several wrapper functions to allow for
easier calls to assert* functions, with less typing. There are also Synapse
specific helpers, to load Cortexes and whole multi-component environments.

Since SynTest is built from unittest.IsolatedAsyncioTestCase, the use of
SynTest is compatible with the unittest and pytest frameworks.  This does not
lock users into a particular test framework; while at the same time allowing
base use to be invoked via the built-in Unittest library. Customizations made
using the various setup and teardown helpers available on
``IsolatedAsyncioTestCase`` should first review our docstrings for any methods
we have overridden.
'''
import io
import os
import sys
import copy
import math
import types
import base64
import shutil
import socket
import asyncio
import inspect
import logging
import tarfile
import zipfile
import tempfile
import unittest
import contextlib
import collections

import unittest.mock as mock

import vcr
import regex
import aiohttp

from prompt_toolkit.formatted_text import FormattedText

import synapse.exc as s_exc
import synapse.axon as s_axon
import synapse.glob as s_glob
import synapse.common as s_common
import synapse.cortex as s_cortex
import synapse.daemon as s_daemon
import synapse.telepath as s_telepath

import synapse.lib.base as s_base
import synapse.lib.cell as s_cell
import synapse.lib.coro as s_coro
import synapse.lib.json as s_json
import synapse.lib.task as s_task
import synapse.lib.const as s_const
import synapse.lib.layer as s_layer
import synapse.lib.nexus as s_nexus
import synapse.lib.storm as s_storm
import synapse.lib.types as s_types
import synapse.lib.mddocs as s_mddocs
import synapse.lib.output as s_output
import synapse.lib.certdir as s_certdir
import synapse.lib.cluster as s_cluster
import synapse.lib.dyndeps as s_dyndeps
import synapse.lib.httpapi as s_httpapi
import synapse.lib.logging as s_logging
import synapse.lib.msgpack as s_msgpack
import synapse.lib.jsonstor as s_jsonstor
import synapse.lib.modelrev as s_modelrev
import synapse.lib.stormsvc as s_stormsvc
import synapse.lib.thishost as s_thishost
import synapse.lib.version as s_version
import synapse.lib.stormtypes as s_stormtypes

import synapse.lib.crypto.rsa as s_rsa
import synapse.lib.crypto.tinfoil as s_tinfoil

import synapse.tools.storm.pkg.gen as s_genpkg

logger = logging.getLogger(__name__)

logging.getLogger('vcr').setLevel(logging.ERROR)

# Default LMDB map size for tests
TEST_MAP_SIZE = s_const.gibibyte

_SYN_ASYNCIO_DEBUG = False
# Check if DEBUG mode was set https://docs.python.org/3/library/asyncio-dev.html#debug-mode
if (s_common.envbool('PYTHONASYNCIODEBUG') or s_common.envbool('PYTHONDEVMODE') or sys.flags.dev_mode):  # pragma: no cover
    _SYN_ASYNCIO_DEBUG = True

# Number of times to sleep when tearing down tests with active bg tasks, in order to
# allow background tasks to tear down cleanly.
_SYNDEV_TASK_BG_ITER = int(os.getenv('SYNDEV_BG_TASK_ITER', 12))
assert _SYNDEV_TASK_BG_ITER >= 0, f'SYNDEV_BG_TASK_ITER must be >=0, got {_SYNDEV_TASK_BG_ITER}'

_TINFOIL_EXT = '.tinfoil'

async def alist(coro):
    return [x async for x in coro]

async def iterBackupData(proxy):
    '''
    Consume proxy.initBackupStream() and yield only the archive data bytes.

    Raises SynErr if the stream terminates with an err message.
    '''
    async for mtyp, minfo in proxy.initBackupStream():
        if mtyp == 'data':
            yield minfo
            continue

        if mtyp == 'err':
            raise s_exc.SynErr(mesg=minfo.get('errmsg', 'backup stream error'))

async def pullBackup(proxy, dstdir):
    '''
    Stream a backup from proxy via initBackupStream() and extract it into dstdir.

    This produces the same on-disk result as the removed runBackup(name=...) API,
    for tests which need a bootable backup directory.
    '''
    dstdir = s_common.gendir(dstdir)
    zippath = s_common.genpath(dstdir, 'backup.zip')
    try:
        with s_common.genfile(zippath) as fd:
            async for byts in iterBackupData(proxy):
                fd.write(byts)

        with zipfile.ZipFile(zippath) as zf:
            for zinfo in zf.infolist():
                # strip the leading 'backup/' archive-root component
                zinfo.filename = zinfo.filename.split('/', 1)[1]
                zf.extract(zinfo, dstdir)

    finally:
        if os.path.isfile(zippath):
            os.unlink(zippath)

def norm(z):
    if isinstance(z, (list, tuple)):
        return tuple([norm(n) for n in z])
    if isinstance(z, dict):
        return {norm(k): norm(v) for (k, v) in z.items()}
    return z

def deguidify(x):
    return regex.sub('[0-9a-f]{32}', '*' * 32, x)

def jsonlines(text: str):
    lines = [k for k in text.split('\n') if k]
    return [s_json.loads(line) for line in lines]

async def waitForBehold(core, events):
    async for mesg in core.behold():
        for event in list(events):
            for key, valu in event.items():
                if mesg.get(key) != valu:
                    break
            else:
                events.remove(event)

        if len(events) == 0:
            break

def _getSyntestTinfoil():
    # Key is s_common.guid('synapse-test').encode()
    return s_tinfoil.TinFoilHat(b'1cd773da866cb7f22a8c15cd38140c8f')

@contextlib.asynccontextmanager
async def matchContexts(testself):
    origenter = s_base.Base.__aenter__
    origexit = s_base.Base.__aexit__
    origstorm = s_cortex.Cortex.storm
    orignodes = s_cortex.Cortex.nodes

    contexts = collections.defaultdict(int)

    async def enter(self):
        contexts[type(self)] += 1
        return await origenter(self)

    async def exit(self, exc, cls, tb):
        contexts[type(self)] -= 1
        await origexit(self, exc, cls, tb)

    async def storm(self, text, opts=None):
        async for mesg in origstorm(self, text, opts=opts):
            yield mesg

        for cont, refs in contexts.items():
            testself.eq(0, refs)

    async def nodes(self, text, opts=None):
        nodes = await orignodes(self, text, opts=opts)

        for cont, refs in contexts.items():
            testself.eq(0, refs)

        return nodes

    with mock.patch('synapse.lib.base.Base.__aenter__', enter):
        with mock.patch('synapse.lib.base.Base.__aexit__', exit):
            with mock.patch('synapse.cortex.Cortex.nodes', nodes):
                with mock.patch('synapse.cortex.Cortex.storm', storm):
                    yield

class PickleableMagicMock(mock.MagicMock):
    def __reduce__(self):
        return mock.MagicMock, ()

class LibTst(s_stormtypes.Lib):
    '''
    LibTst for testing!
    '''
    _storm_locals = (
        {'name': 'beep',
         'deprecated': {'eoldate': '8080-08-08'},
         'desc': '''
        Example storm func.

        Notes:
            It beeps strings!''',
         'type': {'type': 'function', '_funcname': 'beep',
                  'args': (
                      {'name': 'valu', 'type': 'str', 'desc': 'The value to beep.', },
                  ),
                  'returns': {'type': 'str', 'desc': 'The beeped string.', }}},
        {'name': 'someargs',
         'desc': '''Example storm func with args.''',
         'deprecated': {'eolvers': 'v3.0.0', 'mesg': 'This is a test library was deprecated from the day it was made.'},
         'type': {'type': 'function', '_funcname': 'someargs',
                  'args': (
                      {'name': 'valu', 'type': 'str', 'desc': 'The value to beep.', },
                      {'name': 'bar', 'type': 'bool', 'desc': 'The value to beep.', 'default': True, },
                      {'name': 'faz', 'type': 'str', 'desc': 'The value to beep.', 'default': None, },
                  ),
                  'returns': {'type': 'str', 'desc': 'The beeped string.', }}},
    )
    _storm_lib_path = ('test',)

    def addLibFuncs(self):
        self.locls.update({
            'beep': self.beep,
            'someargs': self.someargs,
        })

    async def beep(self, valu):
        '''
        Example storm func
        '''
        ret = f'A {valu} beep!'
        return ret

    async def someargs(self, valu, bar=True, faz=None):
        '''
        Example storm func
        '''
        ret = f'A {valu} beep which {bar} the {faz}!'
        return ret

class LibDepr(s_stormtypes.Lib):
    '''
    Deprecate me!
    '''
    _storm_locals = (
        {'name': 'boop',
         'desc': '''
         An example storm function that's not deprecated on its own, but the entire library is.
         ''',
         'type': {'type': 'function', '_funcname': 'boop',
                  'args': (
                      {'name': 'valu', 'type': 'str', 'desc': 'What to boop.', },
                  ),
                  'returns': {'type': 'str', 'desc': 'The booped.', }}},
    )
    _storm_lib_path = ('depr',)
    _storm_lib_deprecation = {'eolvers': 'v3.0.0'}

    def addLibFuncs(self):  # pragma: no cover
        self.locls.update({
            'boop': self.boop,
        })

    async def boop(self, valu):  # pragma: no cover
        return f'You have been booped, {valu}!'

class TestType(s_types.Type):

    stortype = s_layer.STOR_TYPE_UTF8

    def postTypeInit(self):
        self.setNormFunc(str, self._normPyStr)

    async def _normPyStr(self, valu, opts):
        return valu.lower(), {}

class ThreeType(s_types.Type):

    stortype = s_layer.STOR_TYPE_U8

    async def norm(self, valu, opts=None):
        typehash = self.modl.type('int').typehash
        return 3, {'subs': {'three': (typehash, 3, {})}}

    def repr(self, valu):
        return '3'

# deterministic iden for the built-in 'user' account created by getTestCluster
testuseriden = s_common.guid('user')

testmodel = (
    {

        'interfaces': (
            ('test:interface', {
                'doc': 'test interface',
                'props': (
                    ('size', ('int', {}), {}),
                    ('seen', ('ival', {}), {}),
                    ('names', ('str', {}), {'array': {}}),
                ),
                'interfaces': (
                    ('inet:proto:request', {}),
                ),
            }),
            ('test:virtarray', {
                'doc': 'test interface',
                'props': (
                    ('server', ('inet:server', {}), {'alts': ('servers',)}),
                    ('servers', ('inet:server', {}), {'array': {}}),
                )
            }),
            ('test:unused:iface', {'doc': 'an interface applied to no forms'}),
            # implemented by a form which itself has a child form, so a poly declared for
            # this interface is returned by Model.getPropsByType() for both forms in that
            # chain and a single inbound reference is found more than once
            ('test:fuseiface', {
                'doc': 'an interface implemented by a form which also has a child form',
                'props': (
                    ('note', ('str', {}), {}),
                ),
            }),
        ),
        'types': (
            ('test:type', (None, {'ctor': 'synapse.tests.utils.TestType'}), {'props': ()}),
            ('test:threetype', (None, {'ctor': 'synapse.tests.utils.ThreeType'}), {
                'props': (
                    ('three', ('int', {}), {}),
                ),
            }),
            ('test:ctoronstorm', (None, {'ctor': 'synapse.tests.utils.TestType'}), {
                'on': {'add': {'q': '[ :tick=2025 ]'}},
                'props': (
                    ('tick', ('time', {}), {}),
                ),
            }),
            ('test:poly', (('test:int', {}), ('test:str', {})), {}),
            ('test:guidpoly', (('test:guid', {}), ('meta:source', {})), {}),
            ('test:guidsingle', (('test:guid', {}),), {}),
            ('test:int2030', ('int', {'min': 20, 'max': 30}), {}),
            ('test:type10', ('test:type', {}), {
                'props': (

                    ('intprop', ('test:int2030', {}), {}),
                    ('int2', ('int', {}), {}),
                    ('strprop', ('test:lower', {}), {}),
                    ('guidprop', ('guid', {}), {}),
                    ('locprop', ('loc', {}), {}),
                ),
                'doc': 'A fake type.'}),

            ('test:lower', ('str', {'lower': True}), {}),
            ('test:lowstr', ('str', {'lower': True}), {'props': ()}),

            ('test:time', ('time', {}), {}),

            ('test:ro', ('str', {}), {
                'props': (
                    ('writeable', ('str', {}), {'doc': 'writeable property.'}),
                    ('readable', ('str', {}), {'doc': 'computed property.', 'computed': True}),
                ),
            }),
            ('test:int', ('int', {}), {
                'props': (
                    ('loc', ('loc', {}), {}),
                    ('int2', ('int', {}), {}),
                    ('seen', ('ival', {}), {}),
                    ('type', ('test:str', {}), {'alts': ('types',)}),
                    ('types', ('test:str', {}), {'array': {}}),
                ),
            }),
            ('test:float', ('float', {}), {
                'props': (
                    ('closed', ('test:float:closed', {}), {}),
                    ('open', ('test:float:open', {}), {}),
                ),
            }),
            ('test:float:closed', ('float', {'min': 0.0, 'max': 360.0}), {}),
            ('test:float:open', ('float', {'min': 0.0, 'max': 360.0, 'minisvalid': False, 'maxisvalid': False}), {}),
            ('test:str', ('str', {}), {
                'props': (
                    ('bar', (
                        ('test:str', {}),
                        ('test:int', {}),
                        ('test:comp', {}),
                        ('test:auto', {}),
                        ('test:guid', {}),
                        ('test:virtiface', {}),
                        ('test:ro', {}),
                        ('inet:ip', {}),
                        ('inet:fqdn', {}),
                        ('meta:source', {}),
                        ('ps:person', {})
                    ), {}),
                    ('tick', ('test:time', {}), {}),
                    ('hehe', ('str', {}), {}),
                    ('net', ('inet:net', {}), {}),
                    ('somestr', ('test:str', {}), {}),
                    ('seen', ('ival', {}), {}),
                    ('pivvirt', ('test:virtiface', {}), {}),
                    ('gprop', ('test:guid', {}), {}),
                    ('inhstr', ('test:inhstr', {}), {}),
                    ('inhstrarry', ('test:inhstr', {}), {'array': {}}),
                    ('poly', (
                        ('test:int', {}),
                        ('test:str', {}),
                        ('test:lowstr', {}),
                        ('test:interface', {}),
                        ('inet:server', {}),
                        ('inet:fqdn', {})
                    ), {}),
                    ('polyarry', (
                        ('test:int', {}),
                        ('test:str', {}),
                        ('test:lowstr', {}),
                        ('test:interface', {}),
                        ('inet:server', {}),
                        ('inet:fqdn', {}),
                        ('test:auto', {}),
                        ('test:ro', {}),
                        ('it:dev:int', {}),
                        ('it:dev:str', {})
                    ), {'array': {}}),
                    ('polyarry2', (
                        ('test:int', {}),
                        ('test:guid', {}),
                        ('test:auto', {}),
                        ('test:ro', {})
                    ), {'array': {}}),
                    ('polynonuniq', (
                        ('test:int', {}),
                        ('test:str', {}),
                        ('test:lowstr', {}),
                        ('test:interface', {}),
                        ('inet:server', {}),
                        ('inet:fqdn', {})
                    ), {'array': {'uniq': False, 'sorted': False}}),
                    ('polyint', ('test:interface', {}), {}),
                    ('polyempty', ('test:unused:iface', {}), {}),
                    ('text', ('text', {}), {}),
                    ('textform', ('test:text', {}), {}),
                ),
            }),
            ('test:text', ('text', {}), {'props': ()}),
            ('test:str2', ('test:str', {}), {'props': ()}),
            ('test:baseid', ('str', {}), {'doc': 'A non-form base id type.'}),
            ('test:subid', ('test:baseid', {}), {'props': (), 'doc': 'A form whose type is subof test:baseid.'}),
            ('test:inhstr', ('str', {}), {
                'props': (
                    ('name', ('str', {}), {}),
                ),
            }),
            ('test:inhstr2', ('test:inhstr', {}), {
                'props': (
                    ('child1', ('str', {}), {}),
                ),
            }),
            ('test:inhstr3', ('test:inhstr2', {}), {
                'props': (
                    ('child2', ('str', {}), {}),
                ),
            }),
            ('test:strregex', ('str', {'lower': True, 'strip': True, 'regex': r'^#[^\p{Z}#]+$'}), {'props': ()}),
            ('test:migr', ('str', {}), {
                'props': (
                    ('tick', ('test:time', {}), {}),
                ),
            }),
            ('test:auto', ('str', {}), {'props': ()}),
            ('test:guid', ('guid', {}), {
                'props': (
                    ('name', ('test:str', {}), {}),
                    ('size', ('test:int', {}), {}),
                    ('seen', ('ival', {}), {}),
                    ('tick', ('test:time', {}), {}),
                    ('comp', ('test:comp', {}), {}),
                    ('server', ('inet:server', {}), {}),
                    ('raw', ('data', {}), {}),
                    ('iden', ('guid', {}), {}),
                ),
            }),
            ('test:guidchild', ('test:guid', {}), {'props': ()}),
            ('test:data', ('data', {}), {
                'props': (
                    ('data', ('test:data', {}), {}),
                ),
            }),
            ('test:taxonomy', ('taxonomy', {}), {
                'interfaces': (
                    ('meta:taxonomy', {}),
                ),
                'props': (),
            }),
            ('test:hugenum', ('hugenum', {}), {
                'props': (
                    ('huge', ('test:hugenum', {}), {}),
                ),
            }),

            ('test:arrayprop', ('guid', {}), {
                'props': (
                    ('ints', ('test:int', {}), {'array': {'uniq': False, 'sorted': False}}),
                    ('strs', ('test:str', {}), {'array': {'split': ',', 'uniq': False, 'sorted': False}}),
                    ('strsnosplit', ('test:str', {}), {'array': {'uniq': False, 'sorted': False}}),
                    ('strregexs', ('test:strregex', {}), {'array': {}}),
                    ('children', ('test:arrayprop', {}), {'array': {}}),
                    ('plainstr', ('str', {}), {'array': {'uniq': False}}),
                    ('multivirt', (
                        ('file:path', {}),
                        ('inet:server', {})
                    ), {'array': {'uniq': False}}),
                    ('vers', ('it:version', {}), {'array': {'uniq': False}}),
                ),
            }),

            ('test:comp', ('comp', {'fields': (
                ('hehe', 'test:int'),
                ('haha', 'test:lower'))
            }), {
                'props': (
                    ('hehe', ('test:int', {}), {'computed': True}),
                    ('haha', ('test:lower', {}), {'computed': True}),
                    ('seen', ('ival', {}), {}),
                ),
                'doc': 'A fake comp type.'}),
            ('test:compcomp', ('comp', {'fields': (
                ('comp1', 'test:comp'),
                ('comp2', 'test:comp'))
            }), {
                'props': (
                    ('comp1', ('test:comp', {}), {'computed': True}),
                    ('comp2', ('test:comp', {}), {'computed': True}),
                ),
            }),
            ('test:complexcomp', ('comp', {'fields': (
                ('foo', 'test:int'),
                ('bar', 'str:lower'),
            )}), {
                'props': (
                    ('foo', ('test:int', {}), {'computed': True}),
                    ('bar', ('str:lower', {}), {'computed': True})
                ),
                'doc': 'A complex comp type.'}),

            # deliberately named to sort before test:comp and test:compcomp, so a cascade
            # through it is discovered last but iterates first once a spool has spilled
            ('test:acomp', ('comp', {'fields': (
                ('cc', 'test:compcomp'),
                ('name', 'test:lower'))
            }), {
                'props': (
                    ('cc', ('test:compcomp', {}), {'computed': True}),
                    ('name', ('test:lower', {}), {'computed': True}),
                ),
                'doc': 'A comp type nesting a comp of comps.'}),
            # NOTE: there is deliberately no comp type with an array field here. A comp field
            # must name a named type (Comp._checkMutability) and the array type may not be
            # the base for a named type (Model.addType), so a comp key slot can never be an
            # array.
            # two slots of the same form, so a single fuse renames more than one of a comp's
            # own comp key slots and _computeRenames() has to reach a fixpoint rather than
            # resolving from whichever slot was discovered first
            ('test:pivcomp2', ('comp', {'fields': (
                ('targ1', 'test:pivtarg'),
                ('targ2', 'test:pivtarg'))
            }), {
                'props': (
                    ('targ1', ('test:pivtarg', {}), {'computed': True}),
                    ('targ2', ('test:pivtarg', {}), {'computed': True}),
                ),
                'doc': 'A comp type with two slots of the same form.'}),
            # a guid form whose primary value is the hash of its own deconfliction set, so a
            # computed property holding a node reference is not a comp key slot and cannot be
            # re-derived from the guid
            ('test:fusegutor', ('guid', {}), {
                'props': (
                    ('strref', ('test:str', {}), {'computed': True}),
                    ('note', ('str', {}), {}),
                ),
                'doc': 'A guid form whose deconfliction set holds a node reference.'}),
            # a property declared for a child form rather than for its parent, so repointing
            # it at a parent form node is not possible
            ('test:fusechildref', ('guid', {}), {
                'props': (
                    ('ref', ('test:inhstr2', {}), {}),
                ),
                'doc': 'A form with a property declared for a child form.'}),
            # a comp form with a plain property of the same form as one of its own comp key
            # slots, so a node referencing it through that property is itself renamed by the
            # same fuse which repoints the property
            ('test:fusecomp', ('comp', {'fields': (
                ('targ', 'test:pivtarg'),
                ('name', 'test:lower'))
            }), {
                'props': (
                    ('targ', ('test:pivtarg', {}), {'computed': True}),
                    ('name', ('test:lower', {}), {'computed': True}),
                    ('other', ('test:pivtarg', {}), {}),
                ),
                'doc': 'A comp form with a plain property of its own comp key slot form.'}),
            # a form implementing test:fuseiface which also has a child form, plus a form
            # referencing that interface both as a scalar and as an array
            ('test:fusebase', ('str', {}), {
                'interfaces': (('test:fuseiface', {}),),
                'props': (),
                'doc': 'A form implementing an interface which also has a child form.'}),
            ('test:fusekid', ('test:fusebase', {}), {
                'props': (),
                'doc': 'A child of a form which implements an interface.'}),
            ('test:fuseholder', ('guid', {}), {
                'props': (
                    ('one', ('test:fuseiface', {}), {}),
                    ('many', ('test:fuseiface', {}), {'array': {}}),
                ),
                'doc': 'A form referencing an interface as both a scalar and an array.'}),

            ('test:hexa', ('hex', {}), {'props': (), 'doc': 'anysize test hex type.'}),
            ('test:hex4', ('hex', {'size': 4}), {'props': (), 'doc': 'size 4 test hex type.'}),
            ('test:hexpad', ('hex', {'size': 8, 'zeropad': True}), {'doc': 'size 8 test hex type, zero padded.'}),
            ('test:zeropad', ('hex', {'zeropad': 20}), {'props': (), 'doc': 'test hex type, zero padded to 40 bytes.'}),

            ('test:pivtarg', ('str', {}), {
                'props': (
                    ('name', ('str', {}), {}),
                    ('seen', ('ival', {}), {}),
                ),
            }),
            ('test:pivcomp', ('comp', {'fields': (('targ', 'test:pivtarg'), ('lulz', 'test:str'))}), {
                'props': (
                    ('targ', ('test:pivtarg', {}), {'computed': True}),
                    ('lulz', ('test:str', {}), {'computed': True}),
                    ('tick', ('time', {}), {}),
                    ('size', ('test:int', {}), {}),
                    ('width', ('test:int', {}), {}),
                    ('seen', ('ival', {}), {}),
                ),
            }),
            ('test:haspivcomp', ('int', {}), {
                'props': (
                    ('have', ('test:pivcomp', {}), {}),
                ),
            }),

            ('test:cycle0', ('str', {}), {
                'props': (
                    ('cycle1', ('test:cycle1', {}), {}),
                ),
            }),
            ('test:cycle1', ('str', {}), {
                'props': (
                    ('cycle0', ('test:cycle0', {}), {}),
                ),
            }),

            ('test:hasiface', ('str', {}), {'interfaces': (('test:interface', {}),), 'props': ()}),
            ('test:hasiface2', ('str', {}), {'interfaces': (('test:interface', {}),), 'props': ()}),
            ('test:virtiface', ('guid', {}), {'interfaces': (('test:virtarray', {}),), 'props': ()}),
            ('test:virtiface2', ('guid', {}), {'interfaces': (('test:virtarray', {}),), 'props': ()}),

            ('test:enums:int', ('int', {'enums': ((1, 'fooz'), (2, 'barz'), (3, 'bazz'))}), {'props': ()}),
            ('test:enums:str', ('str', {'enums': 'testx,foox,barx,bazx'}), {'props': ()}),
            ('test:onstorm', ('guid', {}), {
                'on': {'add': {'q': '[ :tick=2025 ]'}},
                'props': (
                    ('tick', ('time', {}), {}),
                    ('name', ('str', {}), {
                        'on': {'set': {'q': '[ :hehe=$node.props.name ]'}},
                    }),
                    ('hehe', ('str', {}), {}),
                    ('ondelprop', ('str', {}), {
                        'on': {'del': {'q': '[ :hehe="deleted" ]'}},
                    }),
                ),
            }),
            ('test:onstorm2', ('guid', {}), {
                'on': {'add': {'q': '[ :tick=2025 ]'}},
                'props': (
                    ('tick', ('time', {}), {}),
                ),
            }),
        ),
        'edges': (
            (('test:interface', 'matches', None), {
                'doc': 'The node matched on the target node.'}),
            ((None, 'test', None), {'doc': 'Test edge'}),
        ),
    },
)

deprmodel = (
    {
        'interfaces': (
            ('test:deprinterface', {
                'doc': 'test interface',
                'props': (
                    ('pdep', ('str', {}), {'deprecated': True}),
                ),
            }),
        ),
        'types': (
            ('test:dep:str', (None, {'ctor': 'synapse.lib.types.Str', 'strip': True}), {
                'deprecated': True,
                'props': (
                    ('beep', ('test:dep:str', {}), {}),
                ),
            }),
            ('test:dep:easy', ('test:str', {}), {
                'deprecated': True,
                'props': (
                    ('guid', ('test:guid', {}), {'deprecated': True}),
                    ('array', ('test:dep:easy', {}), {'array': {}}),
                    ('comp', ('test:dep:comp', {}), {}),
                ),
            }),
            ('test:dep:comp', ('comp', {'fields': (('int', 'test:int'), ('str', 'test:dep:easy'))}), {}),
            ('test:deprprop', ('test:str', {}), {'deprecated': True, 'props': ()}),
            ('test:deprform', ('test:str', {}), {
                'props': (
                    ('deprprop', ('test:deprprop', {}), {'array': {}}),
                    ('okayprop', ('str', {}), {}),
                    ('deprprop2', ('test:str', {}), {'deprecated': True}),
                ),
            }),
            ('test:deprform2', ('test:str', {}), {'deprecated': True, 'props': ()}),
            ('test:deprsub', ('str', {}), {
                'props': (
                    ('range', ('test:range', {}), {}),
                    ('range:min', ('int', {}), {'deprecated': True}),
                    ('range:max', ('int', {}), {}),
                ),
            }),
            ('test:depriface', ('str', {}), {
                'interfaces': (('test:deprinterface', {}),),
                'props': (
                    ('beep', ('test:dep:str', {}), {}),
                ),
            }),
            ('test:range', ('range', {}), {}),
            ('test:deprsub2', ('comp', {'fields': (
                ('name', 'test:str'),
                ('range', 'test:range'))
            }), {
                'props': (
                    ('name', ('str', {}), {}),
                    ('range', ('test:range', {}), {}),
                    ('range:min', ('int', {}), {}),
                    ('range:max', ('int', {}), {'deprecated': True}),
                ),
            }),
        ),
    },
)

class TestCmd(s_storm.Cmd):
    '''
    A test command
    '''

    name = 'testcmd'
    forms = {
        'input': [
            'test:str',
            'inet:ip',
        ],
        'output': [
            'inet:fqdn',
        ],
        'nodedata': [
            ('foo', 'inet:ip'),
            ('bar', 'inet:fqdn'),
        ],
    }

    def getArgParser(self):
        pars = s_storm.Cmd.getArgParser(self)
        return pars

    async def execStormCmd(self, runt, genr):
        async for node, path in genr:
            await runt.printf(f'{self.name}: {node.ndef}')
            yield node, path

class TstEnv:

    def __init__(self):
        self.items = {}
        self.tofini = []

    def __getattr__(self, prop):
        item = self.items.get(prop)
        if item is None:
            raise AttributeError(prop)
        return item

    async def __aenter__(self):
        return self

    async def __aexit__(self, cls, exc, tb):
        await self.fini()

    def add(self, name, item, fini=False):
        self.items[name] = item
        if fini:
            self.tofini.append(item)

    async def fini(self):
        for base in self.tofini:
            await base.fini()

class TstOutPut(s_output.OutPutStr):

    def expect(self, substr, throw=True, whitespace=True):
        '''
        Check if a string is present in the messages captured by the OutPutStr object.

        Args:
            substr (str): String to check for the existence of.
            throw (bool): If True, a missing substr results in a Exception being thrown.

        Returns:
            bool: True if the string is present; False if the string is not present and throw is False.
        '''
        outs = str(self)

        if not whitespace:
            outs = ' '.join(outs.split())
            substr = ' '.join(substr.split())

        if outs.find(substr) == -1:
            if throw:
                mesg = 'TestOutPut.expect(%s) not in %s' % (substr, outs)
                raise s_exc.SynErr(mesg=mesg)
            return False
        return True

    def clear(self):
        self.mesgs.clear()

class CmdGenerator:

    def __init__(self, cmds):
        self.cmds = collections.deque(cmds)

    def addCmd(self, cmd):
        '''
        Add a command to the end of the list of commands returned by the CmdGenerator.

        Args:
            cmd (str): Command to add to the list of commands to return.
        '''
        self.cmds.append(cmd)

    def __call__(self, *args, **kwargs):
        return self._corocall(*args, **kwargs)

    async def _corocall(self, *args, **kwargs):

        if not self.cmds:
            raise Exception('No further actions.')

        retn = self.cmds.popleft()

        if isinstance(retn, (Exception, KeyboardInterrupt)):
            raise retn

        return retn

class LoggerStream(io.StringIO):
    '''
    A stream of log output.
    '''
    def __init__(self, *args, **kwargs):
        io.StringIO.__init__(self, *args, **kwargs)
        self._lines = []
        self._event = asyncio.Event()

    def clear(self):
        self._lines.clear()
        self.seek(0)
        self.truncate()
        self._event.clear()

    def write(self, s):
        io.StringIO.write(self, s)
        self._lines.append(s)
        self._event.set()

    async def expect(self, text, count=1, timeout=6, escape=True):
        '''
        Expect a string to be present in the logged text.

        Args:
            text: String to search the logs for.
            count: Number of occurances of the entry.
            timeout: Amount of time to wait for the text to be logged.
            escape: re.escape() the provided text; to to false is text is a regular expression.

        Returns:
            True if the text is found.
        '''
        try:
            coro = self._expect(text, count=count, escape=escape)
            await asyncio.wait_for(coro, timeout=timeout)
        except TimeoutError:
            logger.warning(f'Pattern [{text}] not found in...')
            [logger.warning(f'    {line}') for line in self._lines]
            raise AssertionError(f'Pattern [{text}] not found!')

    async def _expect(self, text, count=1, escape=True):

        if escape:
            text = regex.escape(text)

        regx = regex.compile(text)

        while True:

            offs = 0
            tally = 0

            for line in self._lines[offs:]:
                offs += 1

                if regx.search(line) is not None:
                    tally += 1

                if tally >= count:
                    return True

            await self._event.wait()
            self._event.clear()

    def jsonlines(self):
        return jsonlines(self.getvalue())

class ProxyServer(s_base.Base):
    '''
    Base for the in-process proxies a live proxy test points a source at.

    A subclass speaks one proxy protocol and, once it has a tunnel, hands both
    ends to _pipe. connects records the (host, port) of every tunnel actually
    established and refused counts the ones turned away for bad credentials, so
    a source which quietly went direct -- or reached somewhere unexpected --
    fails rather than passing. auth ( "user:passwd" ) makes the proxy demand
    credentials, covering the proxy_user / proxy_passwd path.

    A test which needs one of these anits it, points the code under test at its
    url, and asserts on connects afterward. It listens from __anit__ on, so the
    url is available immediately and teardown rides the usual fini.
    '''
    scheme = None

    async def __anit__(self, auth=None):
        await s_base.Base.__anit__(self)

        self.auth = auth

        self.connects = []
        self.refused = 0

        self.server = await asyncio.start_server(self._handle, '127.0.0.1', 0)

        self.onfini(self._onFini)

    async def _onFini(self):
        self.server.close()
        await self.server.wait_closed()

    @property
    def url(self):
        port = self.server.sockets[0].getsockname()[1]
        return f'{self.scheme}://127.0.0.1:{port}'

    def hostport(self, url):
        # the (host, port) a tunnel for the given url should name
        (host, _, port) = url.split('://', 1)[1].partition(':')
        return (host, int(port.partition('/')[0]))

    async def _handle(self, reader, writer):  # pragma: no cover
        raise NotImplementedError

    async def _tunnel(self, host, port, reader, writer, okay, deny):
        '''
        Open the upstream connection and pipe both ways, answering the client
        with the protocol's own success or failure bytes.
        '''
        try:
            (upread, upwrite) = await asyncio.open_connection(host, port)

        except Exception:
            writer.write(deny)
            with contextlib.suppress(Exception):
                await writer.drain()

            writer.close()
            return

        self.connects.append((host, port))

        writer.write(okay)
        await writer.drain()

        await asyncio.gather(self._pipe(reader, upwrite), self._pipe(upread, writer))

    async def _pipe(self, reader, writer):
        try:
            while True:
                byts = await reader.read(65536)
                if not byts:
                    break

                writer.write(byts)
                await writer.drain()

        except Exception:  # pragma: no cover
            # either side going away ends the tunnel, which is normal at teardown
            pass

        finally:
            writer.close()

class ConnectProxy(ProxyServer):
    '''
    An HTTP CONNECT proxy. aiohttp_socks tunnels every request through CONNECT,
    plain http ones included, so a source reaches its server only if this
    accepts the tunnel -- which makes "the query returned rows" evidence on its
    own. Credentials arrive as a Proxy-Authorization header.
    '''
    scheme = 'http'

    async def _handle(self, reader, writer):

        try:
            head = await reader.readuntil(b'\r\n\r\n')

        except Exception:
            writer.close()
            return

        lines = head.decode('latin-1').split('\r\n')
        parts = lines[0].split(' ')

        if parts[0] != 'CONNECT':
            # aiohttp_socks only ever tunnels, so anything else is a test bug
            writer.write(b'HTTP/1.1 405 Method Not Allowed\r\n\r\n')
            await writer.drain()
            writer.close()
            return

        if self.auth is not None and not self._authOk(lines):
            self.refused += 1
            writer.write(b'HTTP/1.1 407 Proxy Authentication Required\r\n'
                         b'Proxy-Authenticate: Basic realm="test"\r\n\r\n')
            await writer.drain()
            writer.close()
            return

        (host, _, port) = parts[1].rpartition(':')

        await self._tunnel(host, int(port), reader, writer,
                           b'HTTP/1.1 200 Connection established\r\n\r\n',
                           b'HTTP/1.1 502 Bad Gateway\r\n\r\n')

    def _authOk(self, lines):
        want = 'Basic ' + base64.b64encode(self.auth.encode()).decode()
        for line in lines[1:]:
            if line.lower().startswith('proxy-authorization:'):
                return line.split(':', 1)[1].strip() == want

        return False

class Socks5Proxy(ProxyServer):
    '''
    A SOCKS5 proxy (RFC 1928). Worth covering alongside the HTTP one because it
    is a different protocol on the wire and, more to the point, authenticates
    differently: credentials are negotiated in the protocol itself (RFC 1929)
    rather than sent as a header, so proxy_user / proxy_passwd take a different
    route through python-socks.
    '''
    scheme = 'socks5'

    async def _handle(self, reader, writer):

        try:
            (vers, nmeths) = await reader.readexactly(2)
            meths = await reader.readexactly(nmeths)

        except Exception:
            writer.close()
            return

        if vers != 0x05:
            writer.close()
            return

        # no auth when the proxy wants none, username/password when it does
        want = 0x00 if self.auth is None else 0x02
        if want not in meths:
            self.refused += 1
            writer.write(b'\x05\xff')
            await writer.drain()
            writer.close()
            return

        writer.write(bytes((0x05, want)))
        await writer.drain()

        if want == 0x02 and not await self._authOk(reader, writer):
            self.refused += 1
            writer.close()
            return

        try:
            (vers, cmd, _, atyp) = await reader.readexactly(4)
            host = await self._readAddr(reader, atyp)
            port = int.from_bytes(await reader.readexactly(2), 'big')

        except Exception:
            writer.close()
            return

        if cmd != 0x01:
            # aiohttp_socks only ever issues CONNECT, so anything else is a test bug
            writer.write(b'\x05\x07\x00\x01' + bytes(6))
            await writer.drain()
            writer.close()
            return

        # the bound address in a reply is unused by the client, so it is zeroed
        await self._tunnel(host, port, reader, writer,
                           b'\x05\x00\x00\x01' + bytes(6),
                           b'\x05\x01\x00\x01' + bytes(6))

    async def _readAddr(self, reader, atyp):

        if atyp == 0x01:
            return socket.inet_ntoa(await reader.readexactly(4))

        if atyp == 0x03:
            (size,) = await reader.readexactly(1)
            return (await reader.readexactly(size)).decode()

        return socket.inet_ntop(socket.AF_INET6, await reader.readexactly(16))

    async def _authOk(self, reader, writer):
        # RFC 1929: version, then a length prefixed username and password
        try:
            (vers, size) = await reader.readexactly(2)
            user = await reader.readexactly(size)
            (size,) = await reader.readexactly(1)
            passwd = await reader.readexactly(size)

        except Exception:
            return False

        okay = f'{user.decode()}:{passwd.decode()}' == self.auth

        writer.write(bytes((0x01, 0x00 if okay else 0x01)))
        await writer.drain()

        return okay

# the proxy protocols a proxy test should run against, so that both the
# tunnelling and the credential handling of each are exercised
PROXIES = (ConnectProxy, Socks5Proxy)

class HttpReflector(s_httpapi.Handler):
    '''Test handler which reflects get/post data back to the caller'''

    def _decode_params(self):
        d = collections.defaultdict(list)
        if self.request.arguments:
            for k, items in self.request.arguments.items():
                for v in items:
                    d[k].append(v.decode())
        return dict(d)

    async def get(self):
        resp = {}
        params = self._decode_params()
        if params:
            resp['params'] = params

        resp['headers'] = dict(self.request.headers)
        resp['path'] = self.request.path

        sleep = resp.get('params', {}).get('sleep')
        if sleep:
            sleep = int(sleep[0])
            await asyncio.sleep(sleep)

        redirect = params.get('redirect')
        if redirect:
            self.add_header('Redirected', '1')
            self.redirect(redirect[0])
            return

        self.sendRestRetn(resp)

    async def post(self):
        self.set_header('Giant', 'x' * 64_000)

        resp = {}
        params = self._decode_params()
        if params:
            resp['params'] = params

        resp['headers'] = dict(self.request.headers)
        resp['path'] = self.request.path

        if self.request.body:
            resp['body'] = s_common.enbase64(self.request.body)
        self.sendRestRetn(resp)

    async def head(self):
        params = self._decode_params()
        redirect = params.get('redirect')
        self.add_header('Head', '1')

        if redirect:
            self.add_header('Redirected', '1')
            self.redirect(redirect[0])
            return

        self.set_status(200)
        return

s_task.vardefault('applynest', lambda: None)

async def _doubleapply(self, indx, item):
    '''
    Just like NexusRoot._apply, but calls the function twice.  Patched in when global variable SYNDEV_NEXUS_REPLAY
    is set.
    '''
    try:
        nestitem = s_task.varget('applynest')
        assert nestitem is None, f'Failure: have nested nexus actions, inner item is {item},  outer item was {nestitem}'
        s_task.varset('applynest', item)

        nexsiden, event, args, kwargs, meta, tick = item

        nexus = self._nexskids[nexsiden]
        func, passitem = nexus._nexshands[event]

        if passitem:
            retn = await func(nexus, *args, nexsitem=(indx, item), **kwargs)
            await func(nexus, *args, nexsitem=(indx, item), **kwargs)
            return retn

        retn = await func(nexus, *args, **kwargs)
        await func(nexus, *args, **kwargs)
        return retn

    finally:
        s_task.varset('applynest', None)

test_schema = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "additionalProperties": False,
        "properties": {
            'key:string': {
                'description': 'Key String. I have a defval!',
                'type': 'string',
                'default': 'Default string!'
            },
            'key:integer': {
                'description': 'Key Integer',
                'type': 'integer',
            },
            'key:number': {
                'description': 'Key Number',
                'type': 'number',
            },
            'key:object': {
                'description': 'Key Object',
                'type': 'object',
            },
            'key:array': {
                'description': 'Key Array',
                'type': 'array',
            },
            'key:bool:defvalfalse': {
                'description': 'Key Bool, defval false.',
                'type': 'boolean',
                'default': False,
            },
            'key:bool:defvaltrue': {
                'description': 'Key Bool, defval true.',
                'type': 'boolean',
                'default': True,
            },

            'key:bool:nodefval': {
                'description': 'Key Bool, no default.',
                'type': 'boolean',
            },
            'key:foo': {
                'description': 'Foo String',
                'type': 'string',
            },
            'key:multi': {
                'description': 'String or integer',
                'type': ['string', 'integer'],
            }
        },
        'type': 'object',
    }

class TestCell00(s_cell.Cell):
    '''
    A minimal Cell subclass with an explicit service type for use as a generic
    service in tests. The base Cell type ( cell ) may not register with an AHA
    deployment, so tests that provision a generic service must use this.
    '''
    celltype = 'testcell00'

class TestCell01(s_cell.Cell):
    '''
    A second generic test service with a distinct type. Since each service type
    is unique within an AHA deployment, tests that register two independent
    ( non-mirror ) generic services under one AHA use this for the second one.
    '''
    celltype = 'testcell01'

class StubStormSvc(s_stormsvc.StormSvc):
    '''
    A stub storm service for sharing directly on a test daemon rather than
    running a whole cell.

    A cortex identifies a storm service by its cell type and requires it to
    advertise the stormservice feature, so a stub must report both from
    getCellInfo() the way a real cell does. Set ``celltype`` to the name the
    service will be registered under.
    '''
    celltype = None

    async def getCellInfo(self):
        return {
            'synapse': {'version': s_version.version},
            'cell': {'type': self.celltype, 'version': s_version.version},
            'features': {'stormservice': '1.0.0'},
        }

class ReloadCell(s_cell.Cell):
    async def postAnit(self):
        self._reloaded = False
        self._reloadevt = None

    async def getCellInfo(self):
        info = await s_cell.Cell.getCellInfo(self)
        info['cell']['reloaded'] = self._reloaded
        return info

    async def addTestReload(self):
        async def func():
            self._reloaded = True
            if self._reloadevt:
                self._reloadevt.set()
            return True

        self.addReloadableSystem('testreload', func)

    async def addTestBadReload(self):
        async def func():
            return 1 / 0

        self.addReloadableSystem('badreload', func)

class SynTest(unittest.IsolatedAsyncioTestCase):
    '''
    Synapse test base class.

    This is a subclass of unittest.IsolatedAsyncioTestCase.

    For performance reasons, the ioloop used to execute tests is not run in debug mode
    by default. A test runner or implementor can use regular Python asyncio environment
    variables or command line switches to enable asyncio debug mode.
    '''
    def _setupAsyncioRunner(self):
        assert self._asyncioRunner is None, 'asyncio runner is already initialized'
        runner = asyncio.Runner(debug=_SYN_ASYNCIO_DEBUG, loop_factory=self.loop_factory)
        self._asyncioRunner = runner

    async def _syn_task_check(self):
        '''
        Log warnings for unfinished synapse background tasks & unclosed asyncio tasks.
        These messages likely indicate unclosed resources from test methods.
        '''
        # We may have bg_tasks that are tearing down. If so, give them a few cycles to run before checking
        # and reporting on them. The most common task here would be Telepath.Proxy._finiAllLinks.
        if s_coro.bgtasks:
            for _ in range(_SYNDEV_TASK_BG_ITER):
                await asyncio.sleep(0)
        all_tasks = asyncio.all_tasks()
        # the call graphs show where a stuck task is waiting
        for task in s_coro.bgtasks:
            graph = asyncio.format_call_graph(task)
            logger.warning(f'Unfinished Synapse background task, this may indicate unclosed resources: {task}\n{graph}')
            if task in all_tasks:
                all_tasks.remove(task)
        for task in all_tasks:
            if getattr(task.get_coro(), '__name__', '') == '_syn_task_check':
                continue
            graph = asyncio.format_call_graph(task)
            logger.warning(f'Unfinished asyncio task, this may indicate unclosed resources: {task}\n{graph}')

    def setUp(self):
        '''
        Test setup method. This is called prior to asyncSetUp.

        This registers a cleanup handler to clear any cached data about IOLoop references.
        This registers an async cleanup handler to warn about unfinished asyncio tasks.

        Implementors who define their own ``setUp`` method should also call this first via ``super()``.

        Examples:

            Setup a custom synchronous resource::

                def teardown():
                    super().setUp()
                    self.my_sync_resource = Foo()
        '''
        self.addAsyncCleanup(self._syn_task_check)
        self.addCleanup(s_glob._clearGlobals)

    def tearDown(self):
        s_logging.reset()

    def checkNode(self, node, expected):
        ex_ndef, ex_props = expected
        model = node.view.core.model
        self.eq(node.ndef[0], ex_ndef[0])
        self.eq(self._striptypes(model, node.form.type, node.ndef[1]), ex_ndef[1])
        [self.propeq(node, k, v, msg=f'Prop {k} does not match') for (k, v) in ex_props.items()]

        diff = {prop for prop in (set(node.getProps()) - set(ex_props)) if not prop.startswith('.')}
        if diff:
            logger.warning('form(%s): untested properties: %s', node.form.name, diff)

    async def checkNodes(self, core, ndefs):
        for ndef in ndefs:
            # normalize the ndef value so callers may pass untyped comp/poly values
            # (norm is idempotent, so already-normalized values are accepted too)
            norm, _ = await core.model.type(ndef[0]).norm(ndef[1])
            node = await core.nodes('', opts={'ndefs': ((ndef[0], norm),)})
            self.len(1, node)

    def printed(self, msgs, text):
        # a helper for testing storm print message output
        for mesg in msgs:
            if mesg[0] == 'print':
                if mesg[1].get('mesg') == text:
                    return

        raise Exception('print output not found: %r' % (text,))

    def skip(self, mesg):
        raise unittest.SkipTest(mesg)

    def getRegrRoot(self):
        '''
        Get the directory which holds the regression cells, one tar per cell
        under a subdirectory per service ( eg cortexes/<name>.tar.gz or axons/<name>.tar.gz ).
        '''
        return s_common.genpath(os.path.dirname(__file__), 'regression')

    @contextlib.contextmanager
    def getRegrDir(self, *path):
        '''
        Extract a regression cell into a temporary directory and yield its path.
        '''
        tarpath = os.path.join(self.getRegrRoot(), *path) + '.tar.gz'
        if not os.path.isfile(tarpath):  # pragma: no cover
            raise Exception(f'regression cell does not exist: {tarpath}')

        with self.getTestDir() as regrdir:
            with tarfile.open(tarpath, 'r:gz') as tar:
                tar.extractall(regrdir, filter='data')
            yield regrdir

    async def waitForActiveMigration(self, core):
        '''
        Wait for any tasks that may occur after anit() returns the object.
        '''
        self.true(await s_coro.event_wait(core._migration_evnt, timeout=30))

    @contextlib.asynccontextmanager
    async def getRegrCore(self, vers, conf=None, maxvers=None):
        with self.withNexusReplay():
            with self.getRegrDir('cortexes', vers) as dirn:
                if maxvers is not None:

                    orig = s_modelrev.ModelRev
                    class ModelRev(orig):
                        def __init__(self, core):
                            orig.__init__(self, core)
                            self.revs = [k for k in self.revs if k[0] <= maxvers]

                    with mock.patch.object(s_modelrev, 'ModelRev', ModelRev):
                        async with await s_cortex.Cortex.anit(dirn, conf=conf) as core:
                            if not core.conf.get('parent'):  # pragma: no cover
                                await self.waitForActiveMigration(core)
                            yield core
                else:
                    async with await s_cortex.Cortex.anit(dirn, conf=conf) as core:
                        if not core.conf.get('parent'):  # pragma: no cover
                            await self.waitForActiveMigration(core)
                        yield core

    @contextlib.asynccontextmanager
    async def getRegrAxon(self, vers, conf=None):
        with self.withNexusReplay():
            with self.getRegrDir('axons', vers) as dirn:
                async with await s_axon.Axon.anit(dirn, conf=conf) as axon:
                    yield axon

    def skipIfNoInternet(self):  # pragma: no cover
        '''
        Allow skipping a test if SYN_TEST_SKIP_INTERNET envar is set.

        Raises:
            unittest.SkipTest if SYN_TEST_SKIP_INTERNET envar is set to a integer greater than 1.
        '''
        if bool(int(os.getenv('SYN_TEST_SKIP_INTERNET', 0))):
            raise unittest.SkipTest('SYN_TEST_SKIP_INTERNET envar set')

    def skipLongTest(self):  # pragma: no cover
        '''
        Allow skipping a test if SYN_TEST_SKIP_LONG envar is set.

        Raises:
            unittest.SkipTest if SYN_TEST_SKIP_LONG envar is set to a integer greater than 1.
        '''
        if bool(int(os.getenv('SYN_TEST_SKIP_LONG', 0))):
            raise unittest.SkipTest('SYN_TEST_SKIP_LONG envar set')

    def skipIfNexusReplay(self):
        '''
        Allow skipping a test if SYNDEV_NEXUS_REPLAY envar is set.

        Raises:
            unittest.SkipTest if SYNDEV_NEXUS_REPLAY envar is set to true value.
        '''
        if s_common.envbool('SYNDEV_NEXUS_REPLAY'):
            raise unittest.SkipTest('SYNDEV_NEXUS_REPLAY envar set')

    def skipIfNoPath(self, path, mesg=None):
        '''
        Allows skipping a test if the test/files path does not exist.

        Args:
            path (str): Path to check.
            mesg (str): Optional additional message.

        Raises:
            unittest.SkipTest if the path does not exist.
        '''
        path = self.getTestFilePath(path)
        if not os.path.exists(path):
            m = f'Path does not exist: {path}'
            if mesg:
                m = f'{m} mesg={mesg}'
            raise unittest.SkipTest(m)

    def getTestOutp(self):
        '''
        Get a Output instance with a expects() function.

        Returns:
            TstOutPut: A TstOutPut instance.
        '''
        return TstOutPut()

    def thisEnvMust(self, *envvars):
        '''
        Requires a host must have environment variables set to truthy values.

        Args:
            *envars: Environment variables to require being present.
        '''
        for envar in envvars:
            if not s_common.envbool(envar):
                self.skip(f'Envar {envar} is not set to a truthy value.')

    def thisEnvMustNot(self, *envvars):
        '''
        Requires a host must not have environment variables set to truthy values.

        Args:
            *envars: Environment variables to require being absent or set to falsey values.
        '''
        for envar in envvars:
            if s_common.envbool(envar):
                self.skip(f'Envar {envar} is set to a truthy value.')

    def thisHostMust(self, **props):  # pragma: no cover
        '''
        Requires a host having a specific property.

        Args:
            **props:

        Raises:
            unittest.SkipTest if the required property is missing.
        '''
        for k, v in props.items():
            if s_thishost.get(k) != v:
                raise unittest.SkipTest('skip thishost: %s!=%r' % (k, v))

    def thisHostMustNot(self, **props):  # pragma: no cover
        '''
        Requires a host to not have a specific property.

        Args:
            **props:

        Raises:
            unittest.SkipTest if the required property is missing.
        '''

        for k, v in props.items():
            if s_thishost.get(k) == v:
                raise unittest.SkipTest('skip thishost: %s==%r' % (k, v))

    @contextlib.asynccontextmanager
    async def getTestAxon(self, dirn=None, conf=None):
        '''
        Get a test Axon as an async context manager.

        Returns:
            s_axon.Axon: A Axon object.
        '''

        if conf is None:
            conf = {}
        conf = copy.deepcopy(conf)

        with self.withNexusReplay():
            if dirn is not None:
                async with await s_axon.Axon.anit(dirn, conf) as axon:
                    yield axon

                return

            with self.getTestDir() as dirn:
                async with await s_axon.Axon.anit(dirn, conf) as axon:
                    yield axon

    @contextlib.contextmanager
    def withCliPromptMockExtendOutp(self, outp):
        '''
        Context manager to mock our use of Prompt Toolkit's print_formatted_text function and
        extend the lines to an an output object.

        Args:
            outp (TstOutPut): The outp to extend.

        Notes:
            This extends the outp with the lines AFTER the context manager has exited.

        Returns:
            mock.MagicMock: Yields a mock.MagicMock object.
        '''
        with self.withCliPromptMock() as patch:
            yield patch
        self.extendOutpFromPatch(outp, patch)

    @contextlib.contextmanager
    def withCliPromptMock(self):
        '''
        Context manager to mock our use of Prompt Toolkit's print_formatted_text function.

        Returns:
            mock.MagicMock: Yields a mock.MagikMock object.
        '''
        with mock.patch('synapse.lib.cli.print_formatted_text',
                        mock.MagicMock(return_value=None)) as patch:  # type: mock.MagicMock
            yield patch

    @contextlib.asynccontextmanager
    async def withSetLoggingMock(self):
        '''
        Context manager to mock calls to the logging setup function to avoid unittests calling logging.basicconfig.

        Returns:
            mock.MagicMock: Yields a mock.MagicMock object.
        '''
        with mock.patch('synapse.lib.logging.setup',
                        PickleableMagicMock(return_value=dict())) as patch:  # type: mock.MagicMock
            yield patch

    def getMagicPromptLines(self, patch):
        '''
        Get the text lines from a MagicMock object from withCliPromptMock.

        Args:
            patch (mock.MagicMock): The MagicMock object from withCliPromptMock.

        Returns:
            list: A list of lines.
        '''
        self.true(patch.called, 'Assert prompt was called')
        lines = []
        for args in patch.call_args_list:
            arg = args[0][0]
            if isinstance(arg, str):
                lines.append(arg)
                continue
            if isinstance(arg, FormattedText):
                color, text = arg[0]
                lines.append(text)
                continue
            raise ValueError(f'Unknown arg: {type(arg)}/{arg}')
        return lines

    def getMagicPromptColors(self, patch):
        '''
        Get the colored lines from a MagicMock object from withCliPromptMock.

        Args:
            patch (mock.MagicMock): The MagicMock object from withCliPromptMock.

        Returns:
            list: A list of tuples, containing color and line data.
        '''
        self.true(patch.called, 'Assert prompt was called')
        lines = []
        for args in patch.call_args_list:
            arg = args[0][0]
            if isinstance(arg, str):
                continue
            if isinstance(arg, FormattedText):
                color, text = arg[0]
                lines.append((color, text))
                continue
            raise ValueError(f'Unknown arg: {type(arg)}/{arg}')
        return lines

    def extendOutpFromPatch(self, outp, patch):
        '''
        Extend an Outp with lines from a magicMock object from withCliPromptMock.

        Args:
            outp (TstOutPut): The outp to extend.
            patch (mock.MagicMock): The patch object.

        Returns:
            None: Returns none.
        '''
        lines = self.getMagicPromptLines(patch)
        [outp.printf(line) for line in lines]

    @contextlib.asynccontextmanager
    async def getTestReadWriteCores(self, conf=None, dirn=None):
        '''
        Get a read/write core pair.

        Notes:
            By default, this returns the same cortex.  It is expected that
            a test which needs two distinct Cortexes implements the bridge
            themselves.

        Returns:
            (s_cortex.Cortex, s_cortex.Cortex): A tuple of Cortex objects.
        '''
        async with self.getTestCore(conf=conf, dirn=dirn) as core:
            yield core, core

    @contextlib.contextmanager
    def withNexusReplay(self, replay=False):
        '''
        Patch so that the Nexus apply log is applied twice. Useful to verify idempotency.

        Args:
            replay (bool): Set the default value of resolving the existence of SYNDEV_NEXUS_REPLAY variable.
                           This can be used to force the apply patch without using the environment variable.

        Notes:
            This is applied if the environment variable SYNDEV_NEXUS_REPLAY is set
            to a non zero value or the replay argument is set to True.

        Returns:
            contextlib.ExitStack: An exitstack object.
        '''
        replay = s_common.envbool('SYNDEV_NEXUS_REPLAY', defval=str(replay))

        with contextlib.ExitStack() as stack:
            if replay:
                stack.enter_context(mock.patch.object(s_nexus.NexsRoot, '_apply', _doubleapply))
            yield stack

    @contextlib.asynccontextmanager
    async def getTestCore(self, conf=None, dirn=None):
        '''
        Get a simple test Cortex as an async context manager.

        Returns:
            s_cortex.Cortex: A Cortex object.
        '''
        conf = self.getCellConf(conf=conf)

        with self.withNexusReplay():

            with self.mayTestDir(dirn) as dirn:

                orig = s_cortex.Cortex._loadModels

                async def _loadTestModel(self):
                    await orig(self)

                    if not hasattr(self, 'patched'):
                        self.patched = True
                        await self._addModelDefs(testmodel)

                with mock.patch('synapse.cortex.Cortex._loadModels', _loadTestModel):
                    async with await s_cortex.Cortex.anit(dirn, conf=conf) as core:
                        yield core

    @contextlib.asynccontextmanager
    async def getTestCoreAndProxy(self, conf=None, dirn=None):
        '''
        Get a test Cortex and the Telepath Proxy to it.

        Returns:
            (s_cortex.Cortex, s_cortex.CoreApi): The Cortex and a Proxy representing a CoreApi object.
        '''
        async with self.getTestCore(conf=conf, dirn=dirn) as core:
            core.conf['storm:log'] = True
            core.stormlog = True
            async with core.getLocalProxy() as prox:
                yield core, prox

    @contextlib.asynccontextmanager
    async def getTestJsonStor(self, dirn=None, conf=None):

        conf = self.getCellConf(conf=conf)

        with self.withNexusReplay():
            if dirn is not None:
                async with await s_jsonstor.JsonStorCell.anit(dirn, conf) as jsonstor:
                    yield jsonstor

                return

            with self.getTestDir() as dirn:
                async with await s_jsonstor.JsonStorCell.anit(dirn, conf) as jsonstor:
                    yield jsonstor

    @contextlib.asynccontextmanager
    async def getTestDmon(self):
        with self.getTestDir(mirror='certdir') as certpath:
            self.decTinFoilDir(certpath)
            certdir = s_certdir.CertDir(path=certpath)
            s_certdir.addCertPath(certpath)
            async with await s_daemon.Daemon.anit(certdir=certdir) as dmon:
                await dmon.listen('tcp://127.0.0.1:0/')
                with mock.patch('synapse.lib.certdir.defdir', certdir):
                    yield dmon
            s_certdir.delCertPath(certpath)

    @contextlib.asynccontextmanager
    async def getTestCell(self, ctor=s_cell.Cell, conf=None, dirn=None):
        '''
        Get a test Cell.
        '''
        conf = self.getCellConf(conf=conf)
        with self.withNexusReplay():
            with self.mayTestDir(dirn) as dirn:
                async with await ctor.anit(dirn, conf=conf) as cell:
                    yield cell

    @contextlib.asynccontextmanager
    async def getTestCoreProxSvc(self, ssvc, ssvc_conf=None, core_conf=None):
        '''
        Get a test Cortex, the Telepath Proxy to it, and a test service instance.

        Args:
            ssvc: Ctor to the Test Service.
            ssvc_conf: Service configuration.
            core_conf: Cortex configuration.

        Returns:
            (s_cortex.Cortex, s_cortex.CoreApi, testsvc): The Cortex, Proxy, and service instance.
        '''
        async with self.getTestCoreAndProxy(core_conf) as (core, prox):
            async with self.getTestCell(ssvc, ssvc_conf) as testsvc:
                await self.addSvcToCore(testsvc, core)

                yield core, prox, testsvc

    @contextlib.contextmanager
    def mayTestDir(self, dirn: str | None) -> contextlib.AbstractContextManager[str, None, None]:
        '''
        Convenience method to make a temporary directory or use an existing one.

        Args:
            dirn: Directory to use, or None.

        Returns:
            The directory to use.
        '''
        if dirn is not None:
            yield dirn
            return

        with self.getTestDir() as dirn:
            yield dirn

    def _tinFoilCopyFile(self, src, dst):
        '''The actual tinfoil decode + copy logic'''
        with open(src, 'rb') as fd:
            buf = _getSyntestTinfoil().dec(fd.read())
        self.nn(buf, f'Failed to decode {src=}')
        with s_common.genfile(dst) as fd:
            fd.write(buf)
        shutil.copystat(src, dst)

    def _tinFoilCopy(self, src, dst):
        '''
        shututil copy_function which replaces *.tinfoil src files with their decoded
        files w/o the .tinfoil extension.
        '''
        if src.endswith(_TINFOIL_EXT):
            _dst = dst[:-len(_TINFOIL_EXT)]
            self._tinFoilCopyFile(src, _dst)
        else:
            shutil.copy2(src, dst)

    def decTinFoilDir(self, dirn):
        '''
        Recursively walk a directory for .tinfoil files and replace them with their decoded versions.

        Args:
            dirn (str): The directory to walk.
        '''
        for path, _, fns in os.walk(dirn):
            for fn in fns:
                if fn.endswith(_TINFOIL_EXT):
                    src = os.path.join(path, fn)
                    dst = src[:-len(_TINFOIL_EXT)]
                    self._tinFoilCopyFile(src, dst)
                    os.unlink(src)

    def _decTinFoilFile(self, *names):
        '''Return the decoded bytes of a tinfoil-encoded test file.'''
        with open(self.getTestFilePath(*names), 'rb') as fd:
            return _getSyntestTinfoil().dec(fd.read())

    def addTestCodeCa(self, cell):
        '''
        Trust the static test code signing CA ( CN=test ) in the given cell's certdir.

        Args:
            cell (s_cell.Cell): The cell which verifies code signatures.
        '''
        cell.certdir.saveCaCertByts(self._decTinFoilFile('certdir', 'cas', 'ca.crt.tinfoil'))

    def signTestPkgDef(self, pkgdef, name='codesign'):
        '''
        Sign a Storm package definition in place with a static test code signing identity.

        The signature matches s_genpkg.signPkgDef(). The "codesign" identity chains to the
        CA installed by addTestCodeCa(); the "untrusted" identity chains to an absent CA.

        Args:
            pkgdef (dict): The Storm package definition to sign.
            name (str): The code signing identity to sign as.

        Returns:
            dict: The pkgdef which was signed.
        '''
        cert = self._decTinFoilFile('certdir', 'code', f'{name}.crt.tinfoil').decode()
        pkey = s_rsa.PriKey.load(self._decTinFoilFile('certdir', 'code', f'{name}.key.tinfoil'), fmt='pem')

        signdef = s_msgpack.deepcopy(pkgdef)
        signdef.pop('metadata', None)

        pkgdef.setdefault('metadata', {})['codesign'] = {
            'cert': cert,
            'sign': s_common.ehex(pkey.signitem(signdef)),
        }

        return pkgdef

    @contextlib.asynccontextmanager
    async def getTestAha(self, conf=None, dirn=None, ctor=None):
        '''
        Boot a standalone AHA cell for testing. Delegates the actual boot
        ( network/hostname conf defaults, post-boot listen port fixup, and the
        leader self-registration wait ) to synapse.lib.cluster.bootAha(); this
        wrapper only adds test-specific behavior ( nexus replay patching, a
        temp dir, and seeding pre-generated, checked-in certs to skip CA
        generation cost across many test boots ).

        Note:
            Certs pre-made for the default ``synapse`` network are seeded
            unconditionally: AHA's own CA lookup ( AhaCell._initCaCert() ) is
            keyed by the resolved ``aha:network`` name, so seeding them ahead
            of a differently-named network is a no-op -- AHA generates a
            fresh CA for that name instead of using the mismatched one.
        '''
        with self.withNexusReplay():

            with self.mayTestDir(dirn) as dirn:

                dstpath = os.path.join(dirn, 'certs')
                if not os.path.isdir(dstpath):
                    srcpath = self.getTestFilePath('aha/certs')
                    shutil.copytree(srcpath, dstpath, copy_function=self._tinFoilCopy)

                async with s_cluster.bootAha(conf=conf, dirn=dirn, ctor=ctor) as aha:
                    yield aha

    def getCellConf(self, conf=None):
        if conf is None:
            conf = {}
        conf = s_msgpack.deepcopy(conf)
        conf.setdefault('health:sysctl:checks', False)
        return conf

    @contextlib.asynccontextmanager
    async def addSvcToAha(self, aha, svcname, ctor,
                          conf=None, dirn=None, provinfo=None):
        '''
        Creates a service and provisions it in an Aha network via the provisioning API.

        This assumes the Aha cell has a provision:listen and aha:urls set.

        Args:
            aha: Aha cell.
            svcname (str): Service name.
            ctor: Service class to add.
            conf (dict): Optional service conf.
            dirn (str): Optional directory.
            provinfo (dict): Optional provisioning info.

        Notes:
            The config data for the cell is pushed into dirn/cell.yaml.
            The cells are created with the ``ctor.anit()`` function.
        '''
        onetime = await aha.addAhaSvcProv(svcname, provinfo=provinfo)

        conf = self.getCellConf(conf=conf)
        conf['aha:provision'] = onetime

        with self.mayTestDir(dirn) as dirn:
            s_common.yamlsave(conf, dirn, 'cell.yaml')
            async with await ctor.anit(dirn) as svc:
                await aha._waitAhaSvcOnline(f'{svcname}...', timeout=10)
                yield svc

    async def waitCoreStormSvc(self, core, name, timeout=15):
        '''
        Wait ( up to timeout ) for a Cortex to automatically discover an AHA
        registered storm service of the given cell type and become ready to use
        it. Returns the StormSvcClient, or None on timeout.
        '''
        if not await core.waitStormSvc(name, timeout=timeout):
            return None

        return core.getStormSvc(name)

    async def addSvcToCore(self, svc, core, svcname=None):
        '''
        Add a service to a Cortex using telepath over tcp.

        Notes:
            A storm service is registered under its cell type name, which is used
            by default.
        '''
        if svcname is None:
            svcname = svc.getCellType()

        svc.dmon.share('svc', svc)
        root = await svc.auth.getUserByName('root')
        await root.setPasswd('root')
        info = await svc.dmon.listen('tcp://127.0.0.1:0/')
        svc.dmon.test_addr = info
        host, port = info
        surl = f'tcp://root:root@127.0.0.1:{port}/svc'
        await self.runCoreNodes(core, f'service.add {svcname} {surl}')
        await self.runCoreNodes(core, f'$lib.service.wait({svcname})')

    @contextlib.asynccontextmanager
    async def getTestCoreProv(self, coreconf=None, axon=True, jsonstor=True, aha=None, ctor=None, model=True, dirn=None):
        '''
        Boot an AHA network with a Cortex which discovers its axon and jsonstor
        peers by cell type. Yields (core, axon, jsonstor); axon and jsonstor are
        None when not requested. Pass an existing ``aha`` to provision additional
        services ( eg a power-up ) into the same network. Set ``model=False`` to
        skip loading the synapse test model into the Cortex.
        '''
        if ctor is None:
            ctor = s_cortex.Cortex

        async with contextlib.AsyncExitStack() as stack:

            if aha is None:
                aha = await stack.enter_async_context(self.getTestAha())

            # stash the aha so callers can provision a power-up into the same
            # network ( eg self.addSvcToAha(self.prov_aha, '00.search', ...) )
            # without an extra getTestAha() context level.
            prevaha = getattr(self, 'prov_aha', None)
            self.prov_aha = aha
            stack.callback(setattr, self, 'prov_aha', prevaha)

            axoncell = None
            if axon:
                axoncell = await stack.enter_async_context(self.addSvcToAha(aha, '00.axon', s_axon.Axon))

            jsoncell = None
            if jsonstor:
                jsoncell = await stack.enter_async_context(self.addSvcToAha(aha, '00.jsonstor', s_jsonstor.JsonStorCell))

            core = await stack.enter_async_context(self.addSvcToAha(aha, '00.cortex', ctor, conf=coreconf, dirn=dirn))

            # load the test model into the Cortex after boot ( robust against
            # test ordering, unlike patching Cortex._loadModels ).
            if model:
                await core._addModelDefs(testmodel)

            yield core, axoncell, jsoncell

    # maps a service type to the ctor used to boot it in getTestCluster(). values
    # may be dotted-path strings ( resolved lazily to avoid eager imports ) or
    # ctors. Subclasses ( eg the enterprise TstBase ) override for their types.
    testsvc_ctors = {
        'aha': 'synapse.lib.aha.AhaCell',
        'axon': 'synapse.axon.Axon',
        'cortex': 'synapse.cortex.Cortex',
        'jsonstor': 'synapse.lib.jsonstor.JsonStorCell',
    }

    def getTestSvcCtor(self, celltype):
        ctor = self.testsvc_ctors.get(celltype)
        if ctor is None:
            mesg = f'No test service ctor registered for service type: {celltype}'
            raise s_exc.BadArg(mesg=mesg, celltype=celltype)

        if isinstance(ctor, str):
            ctor = s_dyndeps.getDynLocal(ctor)

        return ctor

    @contextlib.asynccontextmanager
    async def getTestCluster(self, svcs=None, dirn=None):
        '''
        Boot a set of services on a single AHA network under one temp dir.

        Args:
            svcs (dict): Maps a service type ( eg 'cortex', 'axon', 'search' ) to
                an envelope dict with keys ``conf`` ( the service config dict ),
                ``ctor`` ( an explicit cell ctor override ), ``mirrors`` ( the
                number of mirrors to boot alongside the leader; defaults to 0,
                ie leader only ), and ``model`` ( for a 'cortex', whether to load
                the synapse test model; defaults to True ). The special key
                ``aha`` configures the AHA cell via a ``conf`` envelope; an AHA
                network is always created.
            dirn (str): Optional base directory for all services.

        Notes:
            Services locate their peers by cell type via AHA. Requesting a
            'cortex' implicitly also boots an 'axon' and 'jsonstor'. Any deployed
            Storm service is auto-discovered by the Cortex via AHA. Additional
            services may be booted onto the same network afterwards with the
            returned cluster's addSvc() method.

            Every booted Cortex is given known test credentials: the ``root``
            password is set to ``secret`` and a ``user`` account is created with
            email ``user@example.com`` and password ``secret``. Tests should use
            these built-in credentials rather than creating their own.

        Yields:
            Cluster: An object exposing the booted services ( one attribute
            per service type for the leader, plus a ``svcs`` dict keyed by AHA
            name ).

        Notes:
            This is a thin, test-specific wrapper ( known certs, nexus replay
            patching, test cortex credentials/model setup ) over the general
            boot/discover/teardown machinery in synapse.lib.cluster.getCluster().
            Certs pre-made for the default ``synapse`` network are seeded
            unconditionally -- see getTestAha() for why that is safe for any
            other network name too.
        '''
        if svcs is None:
            svcs = {'cortex': {}}

        svcs = {celltype: (dict(env) if env is not None else None)
                for (celltype, env) in svcs.items()}

        hasaha = 'aha' in svcs
        ahaenv = svcs.pop('aha', None)

        # getTestSvcCtor() is the source of truth for a test's service ctors
        # ( eg the enterprise TstBase overrides 'cortex' ) -- getCluster()
        # itself requires an explicit ctor= per entry. Split out the
        # cortex/axon/jsonstor peer group
        # -- booted through getCluster() up front, so the test credentials/
        # model below land before any other requested service ( eg a
        # power-up's onload Storm ) that may depend on the 'user' test
        # account already existing -- from any remaining service types,
        # added afterward via addSvc() once creds are set.
        model = True
        coresvcs = {}
        hascortex = 'cortex' in svcs

        for celltype in ('axon', 'jsonstor', 'cortex'):
            if celltype not in svcs and not (hascortex and celltype in ('axon', 'jsonstor')):
                continue

            env = svcs.pop(celltype, None) or {}
            if celltype == 'cortex':
                model = env.pop('model', True)

            env.setdefault('ctor', self.getTestSvcCtor(celltype))
            coresvcs[celltype] = env

        if hasaha:
            coresvcs['aha'] = ahaenv

        extrasvcs = svcs

        with self.withNexusReplay():

            with self.mayTestDir(dirn) as dirn:

                dstpath = s_common.genpath(dirn, '000.aha', 'certs')
                if not os.path.isdir(dstpath):
                    srcpath = self.getTestFilePath('aha/certs')
                    shutil.copytree(srcpath, dstpath, copy_function=self._tinFoilCopy)

                async with s_cluster.getCluster(svcs=coresvcs, dirn=dirn) as clus:

                    cell = clus.get('cortex')
                    if cell is not None:
                        # every test Cortex gets known credentials: the root
                        # password is set to 'secret' and a 'user' account
                        # ( user@example.com / 'secret' ) is created.
                        await cell.auth.rootuser.setPasswd('secret')
                        user = await cell.auth.addUser('user', iden=testuseriden,
                                                        email='user@example.com')
                        await user.setPasswd('secret')

                        if model:
                            await cell._addModelDefs(testmodel)

                    for celltype, env in extrasvcs.items():

                        env = env or {}

                        extra = set(env) - {'conf', 'ctor', 'mirrors'}
                        if extra:
                            mesg = (f'getTestCluster() service {celltype} has invalid '
                                     f'envelope keys: {sorted(extra)}')
                            raise s_exc.BadArg(mesg=mesg)

                        conf = env.get('conf') or {}
                        mirrors = env.get('mirrors', 0)
                        ctor = env.get('ctor') or self.getTestSvcCtor(celltype)

                        for _ in range(1 + mirrors):
                            await clus.addSvc(ctor, conf=conf)

                    yield clus

    async def getHttpsApiInfo(self, cell, name='https-api'):
        '''
        Add an HTTPS listener to a Cell and mint a root user API key.

        Note:
            The listener uses a self-signed certificate with a CN of the cell type,
            so callers must disable TLS verification.

        Args:
            cell (s_cell.Cell): The cell to add the listener to.
            name (str): The name to mint the user API key under.

        Returns:
            (int, str): The listener port and the user API key.
        '''
        host, port = await cell.addHttpsPort(0, host='127.0.0.1')
        apikey, _ = await cell.addUserApiKey(cell.auth.rootuser.iden, name)
        return port, apikey

    def getTestUrl(self, dmon, name, **opts):

        host, port = dmon.addr
        netloc = '%s:%s' % (host, port)

        user = opts.get('user')
        passwd = opts.get('passwd')

        if user is not None and passwd is not None:
            netloc = '%s:%s@%s' % (user, passwd, netloc)

        return 'tcp://%s/%s' % (netloc, name)

    def getTestProxy(self, dmon, name, **kwargs):
        host, port = dmon.addr
        kwargs.update({'host': host, 'port': port})
        return s_telepath.openurl(f'tcp:///{name}', **kwargs)

    @contextlib.contextmanager
    def getTestDir(self, mirror=None, copyfrom=None, chdir=False, startdir=None) -> contextlib.AbstractContextManager[str, None, None]:
        '''
        Get a temporary directory for test purposes.
        This destroys the directory afterwards.

        Args:
            mirror (str): A Synapse test directory to mirror into the test directory.
            copyfrom (str): An arbitrary directory to copy into the test directory.
            chdir (boolean): If true, chdir the current process to that directory. This is undone when the context
                             manager exits.
            startdir (str): The directory under which to place the temporary directory

        Notes:
            The mirror argument is normally used to mirror test directory
            under ``synapse/tests/files``.  This is accomplished by passing in
            the name of the directory (such as ``testcore``) as the mirror
            argument.

            If the ``mirror`` argument is an absolute directory, that directory
            will be copied to the test directory.

        Returns:
            str: The path to a temporary directory.
        '''
        curd = os.getcwd()
        tempdir = tempfile.mkdtemp(dir=startdir)

        try:

            dstpath = tempdir

            if mirror is not None:
                srcpath = self.getTestFilePath(mirror)
                dstpath = os.path.join(dstpath, 'mirror')
                shutil.copytree(srcpath, dstpath)

            elif copyfrom is not None:
                dstpath = os.path.join(dstpath, 'mirror')
                shutil.copytree(copyfrom, dstpath)

            if chdir:
                os.chdir(dstpath)

            yield dstpath

        finally:

            if chdir:
                os.chdir(curd)

            shutil.rmtree(tempdir, ignore_errors=True)

    def getTestFilePath(self, *names):
        import synapse.tests.__init__
        path = os.path.dirname(synapse.tests.__init__.__file__)
        return os.path.join(path, 'files', *names)

    @contextlib.contextmanager
    def getLoggerStream(self, name, struct=True, level=logging.DEBUG):
        '''
        Capture log records from the named logger ( use '' for the root logger ).

        Args:
            name (str): The logger name to capture records from.
            struct (bool): Format the captured records as structured JSON.
            level (int): Only capture records at this level or above.
        '''
        stream = LoggerStream()
        logger = logging.getLogger(name)
        handler = logging.StreamHandler(stream)

        oldlevel = logger.level

        fmtclass = s_logging.JsonFormatter
        if not struct:
            fmtclass = s_logging.TextFormatter

        handler.setFormatter(fmtclass())
        handler.setLevel(level)
        logger.setLevel(logging.DEBUG)

        logger.addHandler(handler)
        try:
            yield stream
        except Exception: # pragma: no cover
            raise
        finally:
            logger.setLevel(oldlevel)
            logger.removeHandler(handler)

    @contextlib.asynccontextmanager
    async def getHttpSess(self, auth=None, port=None, headers=None):
        '''
        Get an aiohttp ClientSession with a CookieJar.

        Args:
            auth (str, str): A tuple of username and password information for http auth.
            port (int): Port number to connect to.
            headers (dict): Default headers to send on every request (e.g. ``{'X-API-KEY': ...}``).

        Notes:
            If auth and port are provided, the session will login to a Synapse cell
            hosted at localhost:port.

        Returns:
            aiohttp.ClientSession: An aiohttp.ClientSession object.
        '''

        jar = aiohttp.CookieJar(unsafe=True)
        conn = aiohttp.TCPConnector(ssl=False)

        async with aiohttp.ClientSession(cookie_jar=jar, connector=conn, headers=headers) as sess:

            if auth is not None:

                if port is None:  # pragma: no cover
                    raise Exception('getHttpSess requires port for auth')

                user, passwd = auth
                async with sess.post(f'https://localhost:{port}/api/v3/login',
                                     json={'user': user, 'passwd': passwd}) as resp:
                    retn = await resp.json()
                    self.eq('ok', retn.get('status'))
                    self.eq(user, retn['result']['name'])

            yield sess

    @contextlib.contextmanager
    def setTstEnvars(self, **props):
        '''
        Set Environment variables for the purposes of running a specific test.

        Args:
            **props: A kwarg list of envars to set. The values set are run
            through str() to ensure we're setting strings.

        Examples:
            Run a test while a envar is set::

                with self.setEnvars(magic='haha') as nop:
                    ret = dostuff()
                    self.true(ret)

        Notes:
            This helper explicitly sets and unsets values in os.environ, as
            os.putenv does not automatically updates the os.environ object.

        Yields:
            None. This context manager yields None. Upon exiting, envars are
            either removed from os.environ or reset to their previous values.
        '''
        old_data = {}
        pop_data = set()
        for key, valu in props.items():
            if valu is None:
                oldv = os.environ.pop(key, None)
                if oldv is not None:
                    old_data[key] = oldv
                continue

            v = str(valu)
            oldv = os.environ.get(key, None)
            if oldv:
                if oldv == v:
                    continue
                else:
                    old_data[key] = oldv
                    os.environ[key] = v
            else:
                pop_data.add(key)
                os.environ[key] = v

        # This context manager is a nop
        try:
            yield None
        except Exception:  # pragma: no cover
            raise
        # Clean up any new envars we set and any old envars we need to reset.
        finally:
            for key in pop_data:
                del os.environ[key]
            for key, valu in old_data.items():
                os.environ[key] = valu

    async def execToolMain(self, func, argv):
        outp = self.getTestOutp()

        if inspect.iscoroutinefunction(func):
            retn = await func(argv, outp=outp)
        else:
            def execmain():
                return func(argv, outp=outp)
            retn = await s_coro.executor(execmain)
        return retn, outp

    @contextlib.contextmanager
    def redirectStdin(self, new_stdin):
        '''
        Temporary replace stdin.

        Args:
            new_stdin(file-like object):  file-like object.

        Examples:
            Patch stdin with a string buffer::

                inp = io.StringIO('stdin stuff\\nanother line\\n')
                with self.redirectStdin(inp):
                    main()

            Here's a way to use this for code that's expecting the stdin buffer to have bytes::

                inp = Mock()
                inp.buffer = io.BytesIO(b'input data')
                with self.redirectStdin(inp):
                    main()

        Returns:
            None
        '''
        old_stdin = sys.stdin
        sys.stdin = new_stdin
        yield
        sys.stdin = old_stdin

    def genraises(self, exc, gfunc, *args, **kwargs):
        '''
        Helper to validate that a generator function will throw an exception.

        Args:
            exc: Exception class to catch
            gfunc: Generator function to call.
            *args: Args passed to the generator function.
            **kwargs: Kwargs passed to the generator function.

        Notes:
            Wrap a generator function in a list() call and execute that in a
            bound local using ``self.raises(exc, boundlocal)``. The ``list()``
            will consume the generator until complete or an exception occurs.
        '''
        def testfunc():
            return list(gfunc(*args, **kwargs))

        self.raises(exc, testfunc)

    async def agenraises(self, exc, gfunc):
        '''
        Helper to validate that an async generator will throw an exception.

        Args:
            exc: Exception class to catch
            gfunc: async Generator

        Notes:
            Deprecated and will be removed on 2026-12-31. Use
            `with self.raises(exc): await alist(genr)` instead.
        '''
        s_common.deprdate('SynTest.agenraises()', '2026-12-31')

        with self.raises(exc):
            await alist(gfunc)

    @contextlib.contextmanager
    def setSynDir(self, dirn):
        '''
        Sets s_common.syndir to a specific directory and then unsets it afterwards.

        Args:
            dirn (str): Directory to set syndir to.

        Notes:
            This is to be used as a context manager.
        '''
        olddir = s_common.syndir
        try:
            s_common.syndir = dirn
            yield None
        finally:
            s_common.syndir = olddir

    @contextlib.contextmanager
    def getTestSynDir(self):
        '''
        Combines getTestDir() and setSynDir() into one.
        '''
        with self.getTestDir() as dirn:
            with self.setSynDir(dirn):
                yield dirn

    @contextlib.contextmanager
    def getTestCertDir(self, dirn):
        '''
        Patch the synapse.lib.certdir.certdir singleton and supporting functions
        with a CertDir instance backed by the provided directory.

        Args:
            dirn (str): The directory used to back the new CertDir singleton.

        Returns:
            s_certdir.CertDir: The patched CertDir object that is the current singleton.
        '''
        with mock.patch('synapse.lib.certdir.defdir', dirn):
            # Use the default behavior of creating the certdir from defdir
            # which was just patched
            certdir = s_certdir.CertDir()
            with mock.patch('synapse.lib.certdir.certdir', certdir):
                yield certdir

    def _striptypes(self, model, ptyp, valu):
        '''
        Unwrap a stored, fully-typed value (as produced by Node.get()/pack()) to
        its bare value, dropping type names, so it can be compared against a bare
        expected value.
        '''
        if ptyp.ispoly:
            typename, subvalu = valu
            return self._striptypes(model, model.type(typename), subvalu)

        if ptyp.isarray:
            return tuple(self._striptypes(model, ptyp.arraytype, item) for item in valu)

        if isinstance(ptyp, s_types.Comp):
            return tuple(self._striptypes(model, model.type(ftypename), fvalu)
                         for ftypename, fvalu in valu)

        return valu

    def propeq(self, n, prop, valu, type=None, repr=False, msg=None):
        '''
        Assert a node property is equal to valu.

        For poly/array/comp props the comparison is by value: the stored value's
        type names are dropped (recursively) so the expected value may be given
        bare (e.g. a plain comp tuple).
        '''
        pval = n.repr(prop) if repr else n.get(prop)
        parts = prop.split('.')

        if parts[0]:
            ptyp = n.form.reqProp(parts[0]).type
        else:
            ptyp = n.form.type

        if len(parts) > 1:
            if (mtyp := n.view.core.model.metatypes.get(parts[1])) is not None:
                ptyp = mtyp
            else:
                ptyp = ptyp.getVirtType(parts[1])

        model = n.view.core.model

        if valu is not None and pval is not None and not repr:
            if ptyp.ispoly and type is not None:
                self.eq(pval[0], type, msg=msg)
                mtyp = model.type(type)
                self.eq(valu, self._striptypes(model, mtyp, pval[1]), msg=msg)
                return

            if ptyp.ispoly or ptyp.isarray or isinstance(ptyp, s_types.Comp):
                pval = self._striptypes(model, ptyp, pval)
                ft = self.sorteq if ptyp.isarray else self.eq
                ft(valu, pval, msg=msg)
                return

        ft = self.sorteq if ptyp.isarray else self.eq
        ft(valu, pval, msg=msg)

    def normDrift(self, text):
        '''
        Blank the values a rebuild is allowed to change from one run to the next
        (sha256s, idens and timestamps), so a comparison reports real drift rather
        than a fresh guid or build time.

        Args:
            text (str): The text to normalize.

        Returns:
            str: The text with each volatile value replaced by a placeholder.
        '''
        return s_mddocs.normVolatile(text)

    def eq(self, x, y, msg=None):
        '''
        Assert X is equal to Y
        '''
        self.assertEqual(norm(x), norm(y), msg=msg)

    def eqOrNan(self, x, y, msg=None):
        '''
        Assert X is equal to Y or they are both NaN (needed since NaN != NaN)
        '''
        if math.isnan(x):
            self.assertTrue(math.isnan(y), msg=msg)
            return

        self.eq(x, y, msg=msg)

    def eqish(self, x, y, places=6, msg=None):
        '''
        Assert X is equal to Y within places decimal places
        '''
        self.assertAlmostEqual(x, y, places, msg=msg)

    def ne(self, x, y):
        '''
        Assert X is not equal to Y
        '''
        self.assertNotEqual(norm(x), norm(y))

    def true(self, x, msg=None):
        '''
        Assert X is True
        '''
        self.assertTrue(x, msg=msg)

    def false(self, x, msg=None):
        '''
        Assert X is False
        '''
        self.assertFalse(x, msg=msg)

    def nn(self, x, msg=None):
        '''
        Assert X is not None
        '''
        self.assertIsNotNone(x, msg=msg)
        return x

    def none(self, x, msg=None):
        '''
        Assert X is None
        '''
        self.assertIsNone(x, msg=msg)

    def noprop(self, info, prop):
        '''
        Assert a property is not present in a dictionary.
        '''
        valu = info.get(prop, s_common.novalu)
        self.eq(valu, s_common.novalu)

    def raises(self, *args, **kwargs):
        '''
        Assert a function raises an exception.
        '''
        return self.assertRaises(*args, **kwargs)

    async def asyncraises(self, exc, coro):
        '''
        Assert that awaiting a coroutine raises an exception.

        Notes:
            Deprecated and will be removed on 2026-12-31. Use
            `with self.raises(exc): await coro` instead.
        '''
        s_common.deprdate('SynTest.asyncraises()', '2026-12-31')

        with self.assertRaises(exc):
            await coro

    def sorteq(self, x, y, msg=None, key=None):
        '''
        Assert two sorted sequences are the same.
        '''
        return self.eq(sorted(x, key=key), sorted(y, key=key), msg=msg)

    def isinstance(self, obj, cls, msg=None):
        '''
        Assert a object is the instance of a given class or tuple of classes.
        '''
        self.assertIsInstance(obj, cls, msg=msg)

    def isin(self, member, container, msg=None):
        '''
        Assert a member is inside of a container.
        '''
        self.assertIn(member, container, msg=msg)

    def notin(self, member, container, msg=None):
        '''
        Assert a member is not inside of a container.
        '''
        self.assertNotIn(member, container, msg=msg)

    def gt(self, x, y, msg=None):
        '''
        Assert that X is greater than Y
        '''
        self.assertGreater(x, y, msg=msg)

    def ge(self, x, y, msg=None):
        '''
        Assert that X is greater than or equal to Y
        '''
        self.assertGreaterEqual(x, y, msg=msg)

    def lt(self, x, y, msg=None):
        '''
        Assert that X is less than Y
        '''
        self.assertLess(x, y, msg=msg)

    def le(self, x, y, msg=None):
        '''
        Assert that X is less than or equal to Y
        '''
        self.assertLessEqual(x, y, msg=msg)

    def len(self, x, obj, msg=None):
        '''
        Assert that the length of an object is equal to X
        '''
        gtyps = (
            s_telepath.Genr,
            s_telepath.GenrIter,
            types.GeneratorType)

        if isinstance(obj, gtyps):
            obj = list(obj)

        self.eq(x, len(obj), msg=msg)

    async def agenlen(self, x, obj, msg=None):
        '''
        Assert that the async generator produces x items
        '''
        count = 0
        async for _ in obj:
            count += 1
        self.eq(x, count, msg=msg)

    def stormIsInPrint(self, mesg, mesgs, deguid=False, whitespace=True):
        '''
        Check if a string is present in all of the print messages from a stream of storm messages.

        Args:
            mesg (str): A string to check.
            mesgs (list): A list of storm messages.
        '''
        if deguid:
            mesg = deguidify(mesg)

        print_str = '\n'.join([m[1].get('mesg') for m in mesgs if m[0] == 'print'])
        if not whitespace:
            mesg = ' '.join(mesg.split())
            print_str = ' '.join(print_str.split())

        if deguid:
            print_str = deguidify(print_str)

        self.isin(mesg, print_str)

    def stormNotInPrint(self, mesg, mesgs):
        '''
        Assert a string is not present in all of the print messages from a stream of storm messages.

        Args:
            mesg (str): A string to check.
            mesgs (list): A list of storm messages.
        '''
        print_str = '\n'.join([m[1].get('mesg') for m in mesgs if m[0] == 'print'])
        self.notin(mesg, print_str)

    def stormIsInWarn(self, mesg, mesgs):
        '''
        Check if a string is present in all of the warn messages from a stream of storm messages.

        Args:
            mesg (str): A string to check.
            mesgs (list): A list of storm messages.
        '''
        print_str = '\n'.join([m[1].get('mesg') for m in mesgs if m[0] == 'warn'])
        self.isin(mesg, print_str)

    def stormNotInWarn(self, mesg, mesgs):
        '''
        Assert a string is not present in all of the warn messages from a stream of storm messages.

        Args:
            mesg (str): A string to check.
            mesgs (list): A list of storm messages.
        '''
        print_str = '\n'.join([m[1].get('mesg') for m in mesgs if m[0] == 'warn'])
        self.notin(mesg, print_str)

    def stormIsInErr(self, mesg, mesgs):
        '''
        Check if a string is present in all of the error messages from a stream of storm messages.

        Args:
            mesg (str): A string to check.
            mesgs (list): A list of storm messages.
        '''
        print_str = '\n'.join([m[1][1].get('mesg', '') for m in mesgs if m[0] == 'err'])
        self.isin(mesg, print_str)

    def stormHasNoErr(self, mesgs):
        '''
        Raise an AssertionError if there is a message of type "err" in the list.

        Args:
            mesgs (list): A list of storm messages.
        '''
        for mesg in mesgs:
            if mesg[0] == 'err':
                self.fail(f'storm err mesg found: {mesg}')

    def stormHasNoWarnErr(self, mesgs):
        '''
        Raise an AssertionError if there is a message of type "err" or "warn" in the list.

        Args:
            mesgs (list): A list of storm messages.
        '''
        for mesg in mesgs:
            if mesg[0] in ('err', 'warn'):
                self.fail(f'storm err/warn mesg found: {mesg}')

    def istufo(self, obj):
        '''
        Check to see if an object is a tufo.

        Args:
            obj (object): Object being inspected.

        Notes:
            This does not make any assumptions about the contents of the dictionary.
            This validates the object to be a tuple of length two, containing a str
            or None as the first value, and a dict as the second value.

        Returns:
            None
        '''
        self.isinstance(obj, tuple)
        self.len(2, obj)
        self.isinstance(obj[0], (type(None), str))
        self.isinstance(obj[1], dict)

    @contextlib.contextmanager
    def getTestConfDir(self, name, conf=None):
        with self.getTestDir() as dirn:
            cdir = os.path.join(dirn, name)
            s_common.makedirs(cdir)
            if conf:
                s_common.yamlsave(conf, cdir, 'cell.yaml')
            yield dirn

    async def addCreatorDeleterRoles(self, core):
        '''
        Add two roles to a Cortex *proxy*, the `creator` and `deleter` roles.
        Creator allows for node:add, prop:set and tag:add actions.
        Deleter allows for node:del, prop:del and tag:del actions.

        Args:
            core: Auth enabled cortex.
        '''
        creator = await core.auth.addRole('creator')

        await creator.setRules((
            (True, ('node', 'add')),
            (True, ('node', 'prop', 'set')),
            (True, ('node', 'tag', 'add')),
        ))

        deleter = await core.auth.addRole('deleter')
        await deleter.setRules((
            (True, ('node', 'del')),
            (True, ('node', 'prop', 'del')),
            (True, ('node', 'tag', 'del')),
        ))

        iadd = await core.auth.addUser('icanadd')
        await iadd.grant(creator.iden)
        await iadd.setPasswd('secret')

        idel = await core.auth.addUser('icandel')
        await idel.grant(deleter.iden)
        await idel.setPasswd('secret')

    async def runCoreNodes(self, core, query, opts=None):
        '''
        Run a storm query through a Cortex as a SchedCoro and return the results.
        '''
        async def coro():
            return await core.nodes(query, opts)
        return await core.schedCoro(coro())

ONLOAD_TIMEOUT = int(os.getenv('SYNDEV_PKG_LOAD_TIMEOUT', 30))  # seconds

class StormPkgTest(SynTest):

    vcr = None
    assetdir = None
    pkgprotos = ()

    @contextlib.asynccontextmanager
    async def getTestCore(self, conf=None, dirn=None, prepkghook=None):

        async with SynTest.getTestCore(self, conf=None, dirn=None) as core:

            if prepkghook is not None:
                await prepkghook(core)

            for pkgproto in self.pkgprotos:

                pkgdef = s_genpkg.loadPkgProto(pkgproto, readonly=True)
                pkgname = pkgdef.get('name')

                load_event = asyncio.Event()

                async def func(event):
                    if event[1].get('pkg') == pkgname:
                        load_event.set()

                with core.onWith('core:pkg:onload:complete', func):
                    await core.addStormPkg(pkgdef)
                    self.nn(await asyncio.wait_for(load_event.wait(), timeout=ONLOAD_TIMEOUT),
                            f'Package onload failed to run for {pkgname}')

            if self.assetdir is not None:

                if self.vcr is None:
                    self.vcr = vcr.VCR()

                assetdir = s_common.gendir(self.assetdir)
                vcrname = f'{self.__class__.__name__}.{self._testMethodName}.yaml'
                cass = self.vcr.use_cassette(s_common.genpath(assetdir, vcrname))
                await core.enter_context(cass)

            await self.initTestCore(core)
            yield core

    async def initTestCore(self, core):
        '''
        This is executed after the package has been loaded and a VCR context has been entered.
        '''
        pass
