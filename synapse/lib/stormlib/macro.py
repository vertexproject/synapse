import synapse.exc as s_exc
import synapse.common as s_common

import synapse.lib.storm as s_storm
import synapse.lib.stormtypes as s_stormtypes

macro_set_descr = '''
Set a macro definition in the cortex.

Variables can also be used that are defined outside the definition.

Examples:
    macro.set foobar ${ [+#foo] }

    // Use variable from parent scope
    macro.set bam ${ [ inet:ip=$val ] }
    $val=1.2.3.4 macro.exec bam
'''

macro_del_descr = '''
Remove a macro definition from the cortex.
'''

macro_get_descr = '''
Display the storm query for a macro in the cortex.
'''

macro_list_descr = '''
List the macros set on the cortex.
'''

macro_grant_descr = '''
Set or revoke the permissions granted to a user or role on a macro.

Examples:

    // Give blackout read access to the foobar macro
    macro.grant foobar --user blackout --level read

    // Give the contributor role edit access to the foobar macro
    macro.grant foobar --role contributor --level edit

    // Revoke blackout's access to the foobar macro
    macro.grant foobar --user blackout --revoke

    // Explicitly deny blackout access to the foobar macro
    macro.grant foobar --user blackout --level deny
'''

stormcmds = [
    {
        'name': 'macro.del',
        'desc': macro_del_descr,
        'cmdargs': (
            ('name', {'type': 'str', 'help': 'The name of the macro to delete.'}),
        ),
        'storm': '''
            $lib.macro.del($cmdopts.name)
            $lib.print(`Removed macro: {$cmdopts.name}`)
        ''',
    },
    {
        'name': 'macro.set',
        'desc': macro_set_descr,
        'cmdargs': (
            ('name', {'type': 'str', 'help': 'The name of the macro to set.'}),
            ('storm', {'help': 'The storm command string or embedded query to set.'}),
        ),
        'storm': '''
            $lib.macro.set($cmdopts.name, $cmdopts.storm)
            $lib.print(`Set macro: {$cmdopts.name}`)
        ''',
    },
    {
        'name': 'macro.get',
        'desc': macro_get_descr,
        'cmdargs': (
            ('name', {'type': 'str', 'help': 'The name of the macro to display.'}),
        ),
        'storm': '''
            $mdef = $lib.macro.get($cmdopts.name)
            if $mdef {
                $lib.print($mdef.storm)
            } else {
                $lib.print(`Macro not found: {$cmdopts.name}`)
            }
        ''',
    },
    {
        'name': 'macro.list',
        'desc': macro_list_descr,
        'storm': '''
            $count = $(0)
            for ($name, $mdef) in $lib.macro.list() {
                $user = $lib.auth.users.get($mdef.creator)
                $username = (null)
                if (not $user) {
                    $username = `User not found ({$mdef.creator})`
                } else {
                    $username = $user.name
                }
                $lib.print(`{$name.ljust(20)} (owner: {$username})`)
                $count = $($count + 1)
            }
            $lib.print(`{$count} macros found`)
        ''',
    },
    {
        'name': 'macro.grant',
        'desc': macro_grant_descr,
        'cmdargs': (
            ('name', {'type': 'str', 'help': 'The name of the macro to set permissions on.'}),
            ('--user', {'type': 'str', 'help': 'The name of the user to update.'}),
            ('--role', {'type': 'str', 'help': 'The name of the role to update.'}),
            ('--level', {'type': 'str', 'help': 'The permission level to set (deny, read, edit, or admin).'}),
            ('--revoke', {'type': 'bool', 'action': 'store_true', 'default': False,
                          'help': 'Specify this flag when revoking an existing permission.'}),
        ),
        'storm': '''
            if ((not $cmdopts.level and not $cmdopts.revoke) or ($cmdopts.level and $cmdopts.revoke)) {
                $lib.exit('One of `--level <level>` or `--revoke` is required.')
            }

            if ((not $cmdopts.user and not $cmdopts.role) or ($cmdopts.user and $cmdopts.role)) {
                $lib.exit('One of `--user <username>` or `--role <rolename>` is required.')
            }

            $level = (null)
            if $cmdopts.level {
                $level = $lib.auth.easyperm.level.($cmdopts.level)
                if ($level = null) {
                    $levels = ([])
                    for ($key, $val) in $lib.auth.easyperm.level {
                        $levels.append($key)
                    }

                    $levels = (', ').join($levels)

                    $lib.exit(`Invalid level specified: {$cmdopts.level}. Level must be one of: {$levels}.`)
                }
            }

            if $cmdopts.role {
                $scope = "roles"
                $type = "Role"
                $who = $cmdopts.role
                $auth = $lib.auth.roles.byname($who)
            } else {
                $scope = "users"
                $type = "User"
                $who = $cmdopts.user
                $auth = $lib.auth.users.byname($who)
            }

            if (not $auth) {
                $lib.exit(`{$type} with value {$who} not found.`)
            }

            $lib.macro.grant($cmdopts.name, $scope, $auth.iden, $level)

            if $cmdopts.revoke {
                $lib.print(`Revoked permissions on macro {$cmdopts.name} from {$type.lower()} {$who}.`)
            } else {
                $lib.print(`Set {$cmdopts.level} permissions on macro {$cmdopts.name} for {$type.lower()} {$who}.`)
            }
        ''',
    },
]

class MacroExecCmd(s_storm.Cmd):
    '''
    Execute a named macro.

    Example:

        inet:ip#cno.threat.t80 | macro.exec enrich_foo

    '''

    name = 'macro.exec'
    readonly = True

    def getArgParser(self):
        pars = s_storm.Cmd.getArgParser(self)
        pars.add_argument('name', help='The name of the macro to execute')
        return pars

    async def execStormCmd(self, runt, genr):

        if not self.runtsafe:
            mesg = 'macro.exec does not support per-node invocation'
            raise s_exc.StormRuntimeError(mesg=mesg)

        name = await s_stormtypes.tostr(self.opts.name)

        mdef = runt.view.core.reqStormMacro(name, user=runt.user)

        query = await runt.getStormQuery(mdef['storm'])

        async with runt.getSubRuntime(query) as subr:
            async for nnode, npath in subr.execute(genr=genr):
                yield nnode, npath

@s_stormtypes.registry.registerLib
class LibMacro(s_stormtypes.Lib):
    '''
    A Storm Library for interacting with the Storm Macros in the Cortex.
    '''
    _storm_locals = (
        {'name': 'set', 'desc': 'Add or modify an existing Storm Macro in the Cortex.',
         'type': {'type': 'function', '_funcname': '_funcMacroSet',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'Name of the Storm Macro to add or modify.', },
                      {'name': 'storm', 'type': ['str', 'storm:query'], 'desc': 'The Storm query to add to the macro.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'get', 'desc': 'Get a Storm Macro definition by name from the Cortex.',
         'type': {'type': 'function', '_funcname': '_funcMacroGet',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the macro to get.', },
                  ),
                  'returns': {'type': 'dict', 'desc': 'A macro definition.', }}},
        {'name': 'del', 'desc': 'Delete a Storm Macro by name from the Cortex.',
         'type': {'type': 'function', '_funcname': '_funcMacroDel',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'The name of the macro to delete.', },
                  ),
                  'returns': {'type': 'null', }}},
        {'name': 'list', 'desc': 'Get a list of Storm Macros in the Cortex.',
         'type': {'type': 'function', '_funcname': '_funcMacroList',
                  'returns': {'type': 'list', 'desc': 'A list of `dict` objects containing Macro definitions.', }}},
        {'name': 'mod', 'desc': 'Modify user editable properties of a Storm Macro.',
         'type': {'type': 'function', '_funcname': '_funcMacroMod',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'Name of the Storm Macro to modify.', },
                      {'name': 'info', 'type': 'dict', 'desc': 'A dictionary of the properties to edit.', },
                  ),
                  'returns': {'type': 'null', }}},

        {'name': 'grant', 'desc': 'Modify permissions granted to users/roles on a Storm Macro.',
         'type': {'type': 'function', '_funcname': '_funcMacroGrant',
                  'args': (
                      {'name': 'name', 'type': 'str', 'desc': 'Name of the Storm Macro to modify.', },
                      {'name': 'scope', 'type': 'str', 'desc': 'The scope, either "users" or "roles".', },
                      {'name': 'iden', 'type': 'str', 'desc': 'The user/role iden depending on scope.', },
                      {'name': 'level', 'type': 'int', 'desc': 'The permission level number.', },
                  ),
                  'returns': {'type': 'null', }}},
    )
    _storm_lib_path = ('macro',)

    def getObjLocals(self):
        return {
            'set': self._funcMacroSet,
            'get': self._funcMacroGet,
            'del': self._funcMacroDel,
            'mod': self._funcMacroMod,
            'list': self._funcMacroList,
            'grant': self._funcMacroGrant,
        }

    @s_stormtypes.stormfunc(readonly=True)
    async def _funcMacroList(self):
        macros = await self.runt.view.core.getStormMacros(user=self.runt.user)
        # backward compatible (name, mdef) tuples...
        return [(m['name'], m) for m in macros]

    @s_stormtypes.stormfunc(readonly=True)
    async def _funcMacroGet(self, name):
        name = await s_stormtypes.tostr(name)

        return self.runt.view.core.getStormMacro(name, user=self.runt.user)

    async def _funcMacroDel(self, name):
        name = await s_stormtypes.tostr(name)

        return await self.runt.view.core.delStormMacro(name, user=self.runt.user)

    async def _funcMacroSet(self, name, storm):
        name = await s_stormtypes.tostr(name)
        storm = await s_stormtypes.tostr(storm)

        await self.runt.getStormQuery(storm)

        if self.runt.view.core.getStormMacro(name) is None:
            mdef = {'name': name, 'storm': storm}
            await self.runt.view.core.addStormMacro(mdef, user=self.runt.user)
        else:
            updates = {'storm': storm, 'updated': s_common.now()}
            await self.runt.view.core.modStormMacro(name, updates, user=self.runt.user)

    async def _funcMacroMod(self, name, info):

        name = await s_stormtypes.tostr(name)
        info = await s_stormtypes.toprim(info)

        if not isinstance(info, dict):
            raise s_exc.BadArg(mesg='Macro info must be a dictionary object.')

        for prop, valu in info.items():
            if prop not in ('name', 'desc', 'storm'):
                raise s_exc.BadArg(mesg=f'User may not edit the field: {prop}.')
            if prop == 'storm':
                await self.runt.getStormQuery(valu)

        info['updated'] = s_common.now()
        await self.runt.view.core.modStormMacro(name, info, user=self.runt.user)

    async def _funcMacroGrant(self, name, scope, iden, level):
        name = await s_stormtypes.tostr(name)
        scope = await s_stormtypes.tostr(scope)
        iden = await s_stormtypes.tostr(iden)
        level = await s_stormtypes.toint(level, noneok=True)

        await self.runt.view.core.setStormMacroPerm(name, scope, iden, level, user=self.runt.user)
