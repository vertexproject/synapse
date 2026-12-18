import synapse.lib.cell as s_cell
import synapse.lib.scope as s_scope

import synapse.lib.stormtypes as s_stormtypes

def getRunt(runt):
    # perms are checked against the runtime in scope, falling back to the one which made the object
    return s_scope.get('runt', runt)

@s_stormtypes.registry.registerLib
class LibCounter(s_stormtypes.Lib):
    '''
    A Storm Library for persistent sequential counters.
    '''
    _storm_locals = (
        {'name': 'add', 'desc': '''
            Add a counter which starts at 0.

            Notes:
                The user who adds the counter is given admin permission on it, and other users may read it.
         ''',
         'type': {'type': 'function', '_funcname': '_methAdd',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the counter.'},
                  ),
                  'returns': {'type': 'counter', 'desc': 'The new counter.'}}},
        {'name': 'get', 'desc': 'Get a counter by iden.',
         'type': {'type': 'function', '_funcname': '_methGet',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden of the counter.'},
                  ),
                  'returns': {'type': 'counter', 'desc': 'The counter.'}}},
        {'name': 'del', 'desc': 'Delete a counter.',
         'type': {'type': 'function', '_funcname': '_methDel',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden of the counter.'},
                  ),
                  'returns': {'type': 'null'}}},
        {'name': 'list', 'desc': 'List the counters the current user may read.',
         'type': {'type': 'function', '_funcname': '_methList',
                  'args': (),
                  'returns': {'name': 'yields', 'type': 'counter', 'desc': 'Yields counters.'}}},
    )
    _storm_lib_path = ('counter',)
    _storm_lib_perms = (
        {'perm': ('counter', 'add'), 'gate': 'cortex',
         'desc': 'Controls access to add a counter.',
         'default': True},
    )

    def getObjLocals(self):
        return {
            'add': self._methAdd,
            'get': self._methGet,
            'del': self._methDel,
            'list': self._methList,
        }

    async def _methAdd(self, name):
        name = await s_stormtypes.tostr(name)

        runt = getRunt(self.runt)
        runt.confirm(('counter', 'add'), default=True)

        cdef = await self.runt.view.core.addCounter({'name': name, 'creator': runt.user.iden})
        return Counter(self.runt, cdef['iden'])

    @s_stormtypes.stormfunc(readonly=True)
    async def _methGet(self, iden):
        iden = await s_stormtypes.tostr(iden)

        cdef = self.runt.view.core.reqCounter(iden)
        getRunt(self.runt).confirmEasyPerm(cdef, s_cell.PERM_READ, mesg=f'User requires read permission on counter: {iden}.')

        return Counter(self.runt, iden)

    async def _methDel(self, iden):
        iden = await s_stormtypes.tostr(iden)

        cdef = self.runt.view.core.reqCounter(iden)
        getRunt(self.runt).confirmEasyPerm(cdef, s_cell.PERM_ADMIN, mesg=f'User requires admin permission on counter: {iden}.')

        await self.runt.view.core.delCounter(iden)

    @s_stormtypes.stormfunc(readonly=True)
    async def _methList(self):
        runt = getRunt(self.runt)
        async for cdef in self.runt.view.core.getCounters():
            if runt.allowedEasyPerm(cdef, s_cell.PERM_READ):
                yield Counter(self.runt, cdef['iden'])

@s_stormtypes.registry.registerType
class Counter(s_stormtypes.Prim):
    '''
    Implements the Storm API for a counter.

    Callers (instantiation) of this class must have already checked that the user has at least
    PERM_READ to the counter.
    '''
    _storm_locals = (
        {'name': 'iden', 'desc': 'The iden of the counter.', 'type': 'str'},
        {'name': 'name',
         'desc': 'The name of the counter. Setting it requires edit permission on the counter.',
         'type': {
             'type': ['gtor', 'stor'],
             '_gtorfunc': '_gtorName',
             '_storfunc': '_storName',
             'returns': {'type': 'str'}}},
        {'name': 'value',
         'desc': 'The value the next call to `next()` returns.',
         'type': {
             'type': ['gtor'],
             '_gtorfunc': '_gtorValue',
             'returns': {'type': 'int'}}},
        {'name': 'creator',
         'desc': 'The iden of the user who added the counter.',
         'type': {
             'type': ['gtor'],
             '_gtorfunc': '_gtorCreator',
             'returns': {'type': 'str'}}},
        {'name': 'created',
         'desc': 'The time the counter was added.',
         'type': {
             'type': ['gtor'],
             '_gtorfunc': '_gtorCreated',
             'returns': {'type': 'time'}}},
        {'name': 'updated',
         'desc': 'The time the name or value of the counter was last set.',
         'type': {
             'type': ['gtor'],
             '_gtorfunc': '_gtorUpdated',
             'returns': {'type': 'time'}}},
        {'name': 'permissions',
         'desc': 'The permissions of users and roles on the counter.',
         'type': {
             'type': ['gtor'],
             '_gtorfunc': '_gtorPermissions',
             'returns': {'type': 'dict'}}},
        {'name': 'next', 'desc': '''
            Return the value of the counter and advance it by one.

            Notes:
                Requires edit permission on the counter. On a mirror the value is issued by the leader,
                so each call returns a distinct value.
         ''',
         'type': {'type': 'function', '_funcname': '_methNext',
                  'args': (),
                  'returns': {'type': 'int', 'desc': 'The value of the counter before it was advanced.'}}},
        {'name': 'set', 'desc': '''
            Set the value the next call to `next()` returns.

            Notes:
                Requires admin permission on the counter. Setting a value at or below one already issued
                makes `next()` return those numbers again.
         ''',
         'type': {'type': 'function', '_funcname': '_methSet',
                  'args': (
                      {'name': 'nextval', 'type': 'int', 'desc': 'The value the next call to `next()` returns.'},
                  ),
                  'returns': {'type': 'null'}}},
        {'name': 'setPerm', 'desc': '''
            Set the permission level of a user or role on the counter.

            Notes:
                Requires admin permission on the counter.
         ''',
         'type': {'type': 'function', '_funcname': '_methSetPerm',
                  'args': (
                      {'name': 'iden', 'type': 'str', 'desc': 'The iden of the user or role.'},
                      {'name': 'level', 'type': 'int',
                       'desc': 'The easyperm level for the iden. `(null)` to remove an existing permission.'},
                  ),
                  'returns': {'type': 'boolean', 'desc': '`(true)` if the permission was set.'}}},
    )
    _storm_typename = 'counter'
    _ismutable = False

    def __init__(self, runt, iden, path=None):

        s_stormtypes.Prim.__init__(self, iden, path=path)
        self.runt = runt

        self.locls.update(self.getObjLocals())
        self.locls['iden'] = self.valu

        self.stors.update({
            'name': self._storName,
        })

        self.gtors.update({
            'name': self._gtorName,
            'value': self._gtorValue,
            'creator': self._gtorCreator,
            'created': self._gtorCreated,
            'updated': self._gtorUpdated,
            'permissions': self._gtorPermissions,
        })

    def getObjLocals(self):
        return {
            'next': self._methNext,
            'set': self._methSet,
            'setPerm': self._methSetPerm,
        }

    def __hash__(self):
        return hash((self._storm_typename, self.valu))

    def _reqCounterPerm(self, level, mesg):
        cdef = self.runt.view.core.reqCounter(self.valu)
        getRunt(self.runt).confirmEasyPerm(cdef, level, mesg=f'User requires {mesg} permission on counter: {self.valu}.')
        return cdef

    async def _gtorName(self):
        cdef = self._reqCounterPerm(s_cell.PERM_READ, 'read')
        return cdef.get('name')

    async def _storName(self, name):
        name = await s_stormtypes.tostr(name)
        self._reqCounterPerm(s_cell.PERM_EDIT, 'edit')
        await self.runt.view.core.setCounterName(self.valu, name)

    async def _gtorValue(self):
        self._reqCounterPerm(s_cell.PERM_READ, 'read')
        return await self.runt.view.core.getCounterValue(self.valu)

    async def _gtorCreator(self):
        cdef = self._reqCounterPerm(s_cell.PERM_READ, 'read')
        return cdef.get('creator')

    async def _gtorCreated(self):
        cdef = self._reqCounterPerm(s_cell.PERM_READ, 'read')
        return cdef.get('created')

    async def _gtorUpdated(self):
        cdef = self._reqCounterPerm(s_cell.PERM_READ, 'read')
        return cdef.get('updated')

    async def _gtorPermissions(self):
        cdef = self._reqCounterPerm(s_cell.PERM_READ, 'read')
        return cdef.get('permissions')

    async def _methNext(self):
        self._reqCounterPerm(s_cell.PERM_EDIT, 'edit')
        return await self.runt.view.core.getCounterNext(self.valu)

    async def _methSet(self, nextval):
        nextval = await s_stormtypes.toint(nextval)
        self._reqCounterPerm(s_cell.PERM_ADMIN, 'admin')
        await self.runt.view.core.setCounterNext(self.valu, nextval)

    async def _methSetPerm(self, iden, level):
        iden = await s_stormtypes.tostr(iden)
        level = await s_stormtypes.toint(level, noneok=True)

        self._reqCounterPerm(s_cell.PERM_ADMIN, 'admin')
        await self.runt.view.core.setCounterPerm(self.valu, iden, level)
        return True

    async def stormrepr(self):
        return f'counter: {self.valu}'

    async def _storm_copy(self):
        return self

    async def value(self):
        cdef = self._reqCounterPerm(s_cell.PERM_READ, 'read')
        cdef.pop('nexsoffs', None)
        return cdef
