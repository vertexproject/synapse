import heapq
import regex
import types
import pprint
import asyncio
import logging
import argparse
import textwrap
import contextlib
import collections

import synapse.exc as s_exc
import synapse.common as s_common
import synapse.telepath as s_telepath
import synapse.datamodel as s_datamodel

import synapse.lib.ast as s_ast
import synapse.lib.base as s_base
import synapse.lib.chop as s_chop
import synapse.lib.coro as s_coro
import synapse.lib.node as s_node
import synapse.lib.cache as s_cache
import synapse.lib.const as s_const
import synapse.lib.layer as s_layer
import synapse.lib.scope as s_scope
import synapse.lib.editor as s_editor
import synapse.lib.autodoc as s_autodoc
import synapse.lib.msgpack as s_msgpack
import synapse.lib.schemas as s_schemas
import synapse.lib.spooled as s_spooled
import synapse.lib.hashitem as s_hashitem
import synapse.lib.stormctrl as s_stormctrl
import synapse.lib.stormtypes as s_stormtypes

logger = logging.getLogger(__name__)

endpoint_unconfigured_base = '(user-configured base URL)'

MINMAX_SIZE_MAX = 100
SORT_SIZE_MAX = 20000

addtriggerdescr = '''
Add a trigger to the cortex.

Notes:
    Valid values for condition are:
        * tag:add
        * tag:del
        * node:add
        * node:del
        * prop:set
        * edge:add
        * edge:del

When condition is tag:add or tag:del, you may optionally provide a form name
to restrict the trigger to fire only on tags added or deleted from nodes of
those forms.

The added tag is provided to the query in the `$auto` dictionary variable under
`$auto.opts.tag`.

Simple one level tag globbing is supported, only at the end after a period,
that is aka.* matches aka.foo and aka.bar but not aka.foo.bar. aka* is not
supported.

When the condition is edge:add or edge:del, you may optionally provide a
form name or a destination form name to only fire on edges added or deleted
from nodes of those forms.

Examples:
    // Adds a tag to every inet:ip added
    trigger.add node:add --form inet:ip {[ +#mytag ]}

    // Adds a tag #todo to every node as it is tagged #aka
    trigger.add tag:add --tag aka {[ +#todo ]}

    // Adds a tag #todo to every inet:ip as it is tagged #aka
    trigger.add tag:add --form inet:ip --tag aka {[ +#todo ]}

    // Adds a tag #todo to the N1 node of every refs edge add
    trigger.add edge:add --verb refs {[ +#todo ]}

    // Adds a tag #todo to the N1 node of every seen edge delete, provided that
    // both nodes are of form file:bytes
    trigger.add edge:del --verb seen --form file:bytes --n2form file:bytes {[ +#todo ]}
'''

addcrondescr = '''
Add a recurring cron job to a cortex.

Notes:
    All times are interpreted as UTC.

    The period argument uses a simplified syntax:
        <periodicity>[/<value>...][@<time>]

    Periodicity:
        - minutely: Every minute
        - hourly: Every hour (defaults to minute 0)
        - daily: Every day (defaults to 00:00 UTC)
        - weekly: Every week (defaults to Monday at 00:00 UTC)
        - monthly: Every month (defaults to day 1 at 00:00 UTC)
        - yearly: Every year (defaults to January 1 at 00:00 UTC)

    Value:
        - minutely/N: Every N minutes
        - hourly/N: Every N hours
        - daily/N: Every N days
        - weekly/day1,day2: Specific weekdays (Mon, Tue, Wed, Thu, Fri, Sat, Sun)
        - monthly/day1,day2: Specific days of month (1-31, negative counts from end)

    Time:
        - HH:MM (24-hour format, e.g., 14:30 for 2:30 PM)
        - HH (hour only, minute defaults to 0)
        - :MM (minute only, for hourly periods)
        - :MM,MM,... (comma-separated minutes, e.g., :15,45 runs at minute 15 and 45)

Examples:
    // Run every minute
    cron.add minutely { $lib.print(minutely) }

    // Run every 5 minutes
    cron.add minutely/5 { $lib.print(minutely) }

    // Run every day at midnight UTC
    cron.add daily { $lib.print(daily) }

    // Run every day at 14:30 UTC
    cron.add daily@14:30 { $lib.print(daily) }

    // Run every 2 hours at minute 0
    cron.add hourly/2@:00 { $lib.print(hourly) }

    // Run every hour at minute 25
    cron.add hourly@:25 { $lib.print(hourly) }

    // Run every hour at minute 24 and minute 45
    cron.add hourly@:24,45 { $lib.print(hourly) }

    // Run every Monday and Wednesday at 10:00 UTC
    cron.add weekly/mon,wed@10:00 { $lib.print(weekly) }

    // Run on the 1st and 15th of every month at noon UTC
    cron.add monthly/1,15@12:00 { $lib.print(monthly) }

    // Run on the last day of every month at 00:00 UTC
    cron.add monthly/-1 { $lib.print(monthly) }

    // Run every year on January 1st at midnight UTC
    cron.add yearly { $lib.print(yearly) }

    // Run every year on January 1st at 07:00 UTC
    cron.add yearly@07 { $lib.print(yearly) }

    // Run every year on January 1st at 12:21 UTC
    cron.add yearly@12:21 { $lib.print(yearly) }

    // Run every year on May 14th at midnight UTC
    cron.add yearly/05-14 { $lib.print(yearly) }

    // Run every year on November 12th at 13:43 UTC
    cron.add yearly/11-14@13:43 { $lib.print(yearly) }

    // Run every year on July 1st at 04:44 UTC, November 12th at 15:00 UTC, and January 4th at midnight UTC
    cron.add yearly/07-01@04:44,11-12@15,01-04 { $lib.print(yearly) }
'''

modcrondescr = '''
Modify an existing cron job's properties.

Notes:
    All times are interpreted as UTC.

    The --period argument uses the same syntax as cron.add:
        <periodicity>[/<value>...][@<time>]

    Any combination of properties may be modified at the same time.

Examples:
    // Modify only the query
    cron.mod <iden> --storm { $lib.print(new_query) }

    // Modify only the period (change to daily at 14:30 UTC)
    cron.mod <iden> --period daily@14:30

    // Modify both query and period
    cron.mod <iden> --period weekly/mon,wed@10:00 --storm { $lib.print(updated) }

    // Change to hourly period at minute 25 and enable the cron job
    cron.mod <iden> --period hourly@:25 --enabled true

    // Change to run every 5 minutes
    cron.mod <iden> --period minutely/5
'''

atcrondescr = '''
Adds a non-recurring cron job.

Notes:
    This command accepts one or more time specifications followed by exactly
    one storm query in curly braces.  Each time specification may be in synapse
    time delta format (e.g --day +1) or synapse time format (e.g.
    20501217030432101).  Seconds will be ignored, as cron jobs' granularity is
    limited to minutes.

    All times are interpreted as UTC.

    The other option for time specification is a relative time from now.  This
    consists of a plus sign, a positive integer, then one of 'minutes, hours,
    days'.

    Note that the record for a cron job is stored until explicitly deleted via
    "cron.del".

Examples:
    // Run a storm query in 5 minutes
    cron.at --minute +5 {[inet:ip=1]}

    // Run a storm query tomorrow and in a week
    cron.at --day +1,+7 {[inet:ip=1]}

    // Run a query at the end of the year Zulu
    cron.at --dt 20181231Z2359 {[inet:ip=1]}
'''

viewdeldescr = '''
Delete a view from the cortex.

Notes:
    Deleting a view with the `view.del` command does not delete any of the layers in the view.
    To delete layers, you must use the `layer.del` command separately.
'''

wgetdescr = '''Retrieve bytes from a URL and store them in the axon. Yields inet:urlfile nodes.

Examples:

    // Specify custom headers and parameters
    inet:url=https://vertex.link/foo.bar.txt | wget --headers ({"User-Agent": "Foo/Bar"}) --params ({"clientid": "42"})

    // Download multiple URL targets without inbound nodes
    wget https://vertex.link https://vtx.lk
'''

stormcmds = (
    {
        'name': 'queue.add',
        'desc': 'Add a queue to the cortex.',
        'cmdargs': (
            ('name', {'help': 'The name of the new queue.'}),
        ),
        'storm': '''
            $lib.queue.add($cmdopts.name)
            $lib.print(`queue added: {$cmdopts.name}`)
        ''',
    },
    {
        'name': 'queue.del',
        'desc': 'Remove a queue from the cortex.',
        'cmdargs': (
            ('iden', {'help': 'The iden of the queue to remove.'}),
        ),
        'storm': '''
            $lib.queue.del($cmdopts.iden)
            $lib.print(`queue removed: {$cmdopts.iden}`)
        ''',
    },
    {
        'name': 'queue.list',
        'desc': 'List the queues in the cortex.',
        'storm': '''
            init {
                $conf = ({
                    "columns": [
                        {"name": "iden", "width": 32},
                        {"name": "name", "width": 30},
                        {"name": "creator", "width": 20},
                        {"name": "created", "width": 20},
                        {"name": "size", "width": 10},
                        {"name": "offs", "width": 10},
                    ],
                    "separators": {
                        "row:outline": false,
                        "column:outline": false,
                        "header:row": "#",
                        "data:row": "",
                        "column": "",
                    },
                })
                $printer = $lib.tabular.printer($conf)
            }
            $lib.print('Storm queue list:')
            $queues = $lib.queue.list()
            $lib.print($printer.header())
            for $info in $queues {
                $row = (
                    $info.iden,
                    $info.name,
                    $lib.auth.users.get($info.creator).name,
                    $lib.time.format($info.created, '%Y-%m-%d %H:%M:%S'),
                    $info.size,
                    $info.offs
                )
                $lib.print($printer.row($row))
            }
        ''',
    },
    {
        'name': 'dmon.list',
        'desc': 'List the storm daemon queries running in the cortex.',
        'cmdargs': (),
        'storm': '''
            $lib.print('Storm daemon list:')
            for $info in $lib.dmon.list() {
                if $info.name { $name = $info.name.ljust(20) }
                else { $name = '                    ' }

                $lib.print(`    {$info.iden}:  ({$name}): {$info.status}`)
            }
        ''',
    },
    {
        'name': 'layer.add',
        'desc': 'Add a layer to the cortex.',
        'cmdargs': (
            ('--readonly', {'help': 'Should the layer be readonly.',
                            'action': 'store_true'}),
            ('--growsize', {'help': 'Amount to grow the map size when necessary.', 'type': 'int'}),
            ('--cache-size', {'help': 'Number of storage nodes to cache.', 'type': 'int',
                              'dest': 'cache:size'}),
            ('--name', {'help': 'The name of the layer.'}),
        ),
        'storm': '''
            $opts = $lib.copy($cmdopts)
            // Set valid ldef keys
            $opts.help = $lib.undef
            $layr = $lib.layer.add($opts)
            $lib.print($layr.repr())
            $lib.print("Layer added.")
        ''',
    },
    {
        'name': 'layer.set',
        'desc': 'Set a layer option.',
        'cmdargs': (
            ('iden', {'help': 'Iden of the layer to modify.'}),
            ('name', {'help': 'The name of the layer property to set.'}),
            ('valu', {'help': 'The value to set the layer property to.'}),
        ),
        'storm': '''
            $layr = $lib.layer.get($cmdopts.iden)
            $layr.set($cmdopts.name, $cmdopts.valu)
            $lib.print($layr.repr())
            $lib.print('Layer updated.')
        ''',
    },
    {
        'name': 'layer.del',
        'desc': 'Delete a layer from the cortex.',
        'cmdargs': (
            ('iden', {'help': 'Iden of the layer to delete.'}),
        ),
        'storm': '''
            $lib.layer.del($cmdopts.iden)
            $lib.print(`Layer deleted: {$cmdopts.iden}`)
        ''',
    },
    {
        'name': 'layer.get',
        'desc': 'Get a layer from the cortex.',
        'cmdargs': (
            ('iden', {'nargs': '?',
                      'help': 'Iden of the layer to get. If no iden is provided, the main layer will be returned.'}),
        ),
        'storm': '''
            $layr = $lib.layer.get($cmdopts.iden)
            $lib.print($layr.repr())
        ''',
    },
    {
        'name': 'layer.list',
        'desc': 'List the layers in the cortex.',
        'cmdargs': (),
        'storm': '''
            $lib.print('Layers:')
            for $layr in $lib.layer.list() {
                $lib.print($layr.repr())
            }
        ''',
    },
    {
        'name': 'layer.pull.add',
        'desc': 'Add a pull configuration to a layer.',
        'cmdargs': (
            ('layr', {'help': 'Iden of the layer to pull to.'}),
            ('src', {'help': 'Telepath url of the source layer to pull from.'}),
            ('--offset', {'help': 'Layer offset to begin pulling from',
                          'type': 'int',
                          'default': 0}),
        ),
        'storm': '''
            $layr = $lib.layer.get($cmdopts.layr)
            $pdef = $layr.addPull($cmdopts.src, $cmdopts.offset)
            if $pdef {
                $lib.print(`Layer pull added: {$pdef.iden}`)
            }
        ''',
    },
    {
        'name': 'layer.pull.del',
        'desc': 'Delete a pull configuration from a layer.',
        'cmdargs': (
            ('layr', {'help': 'Iden of the layer to modify.'}),
            ('iden', {'help': 'Iden of the pull configuration to delete.'}),
        ),
        'storm': '''
            $layr = $lib.layer.get($cmdopts.layr)
            $retn = $layr.delPull($cmdopts.iden)
            $lib.print("Layer pull deleted.")
        ''',
    },
    {
        'name': 'layer.pull.list',
        'desc': 'Get a list of the pull configurations for a layer.',
        'cmdargs': (
            ('layr', {'help': 'Iden of the layer to retrieve pull configurations for.'}),
        ),
        'storm': '''
            init {
                $conf = ({
                    "columns": [
                        {"name": "iden", "width": 40},
                        {"name": "user", "width": 10},
                        {"name": "time", "width": 20},
                        {"name": "soffs", "width": 10},
                        {"name": "offs", "width": 10},
                        {"name": "enabled", "width": 8},
                        {"name": "url", "width": 75},
                    ],
                    "separators": {
                        "row:outline": false,
                        "column:outline": false,
                        "header:row": "#",
                        "data:row": "",
                        "column": "",
                    },
                })
                $printer = $lib.tabular.printer($conf)
            }
            $lib.print('Pulls configured:')
            $layr = $lib.layer.get($cmdopts.layr)
            $pulls = $layr.get(pulls)
            if $pulls {
                $lib.print($printer.header())
                for ($iden, $pdef) in $pulls {
                    $row = (
                        $iden,
                        $lib.auth.users.get($pdef.user).name,
                        $lib.time.format($pdef.time, '%Y-%m-%d %H:%M:%S'),
                        $pdef.soffs,
                        $pdef.offs,
                        `{$pdef.enabled}`,
                        $pdef.url,
                    )
                    $lib.print($printer.row($row))
                }
            } else {
                $lib.print('No pulls configured.')
            }
        ''',
    },
    {
        'name': 'layer.push.add',
        'desc': 'Add a push configuration to a layer.',
        'cmdargs': (
            ('layr', {'help': 'Iden of the layer to push from.'}),
            ('dest', {'help': 'Telepath url of the layer to push to.'}),
            ('--offset', {'help': 'Layer offset to begin pushing from.',
                          'type': 'int',
                          'default': 0}),
        ),
        'storm': '''
            $layr = $lib.layer.get($cmdopts.layr)
            $pdef = $layr.addPush($cmdopts.dest, $cmdopts.offset)
            if $pdef {
                $lib.print(`Layer push added: {$pdef.iden}`)
            }
        ''',
    },
    {
        'name': 'layer.push.del',
        'desc': 'Delete a push configuration from a layer.',
        'cmdargs': (
            ('layr', {'help': 'Iden of the layer to modify.'}),
            ('iden', {'help': 'Iden of the push configuration to delete.'}),
        ),
        'storm': '''
            $layr = $lib.layer.get($cmdopts.layr)
            $retn = $layr.delPush($cmdopts.iden)
            $lib.print("Layer push deleted.")
        ''',
    },
    {
        'name': 'layer.push.list',
        'desc': 'Get a list of the push configurations for a layer.',
        'cmdargs': (
            ('layr', {'help': 'Iden of the layer to retrieve push configurations for.'}),
        ),
        'storm': '''
            init {
                $conf = ({
                    "columns": [
                        {"name": "iden", "width": 40},
                        {"name": "user", "width": 10},
                        {"name": "time", "width": 20},
                        {"name": "soffs", "width": 10},
                        {"name": "offs", "width": 10},
                        {"name": "enabled", "width": 8},
                        {"name": "url", "width": 75},
                    ],
                    "separators": {
                        "row:outline": false,
                        "column:outline": false,
                        "header:row": "#",
                        "data:row": "",
                        "column": "",
                    },
                })
                $printer = $lib.tabular.printer($conf)
            }
            $lib.print('Pushes configured:')
            $layr = $lib.layer.get($cmdopts.layr)
            $pushs = $layr.get(pushs)
            if $pushs {
                $lib.print($printer.header())
                for ($iden, $pdef) in $pushs {
                    $row = (
                        $iden,
                        $lib.auth.users.get($pdef.user).name,
                        $lib.time.format($pdef.time, '%Y-%m-%d %H:%M:%S'),
                        $pdef.soffs,
                        $pdef.offs,
                        `{$pdef.enabled}`,
                        $pdef.url,
                    )
                    $lib.print($printer.row($row))
                }
            } else {
                $lib.print('No pushes configured.')
            }
        ''',
    },
    {
        'name': 'version',
        'desc': 'Show version metadata relating to Synapse.',
        'storm': '''
            $comm = $lib.version.commit
            $synv = $lib.version.synapse

            if $comm {
                $comm = $comm.slice(0,7)
            }

            $lib.print(`Synapse Version: {$synv}`)
            $lib.print(`Commit Hash: {$comm}`)
        ''',
    },
    {
        'name': 'view.add',
        'desc': 'Add a view to the cortex.',
        'cmdargs': (
            ('--name', {'default': None, 'help': 'The name of the new view.'}),
            ('--worldreadable', {'type': 'bool', 'default': False, 'help': 'Grant read access to the `all` role.'}),
            ('--layers', {'default': [], 'nargs': '*', 'help': 'Layers for the view.'}),
        ),
        'storm': '''
            $view = $lib.view.add($cmdopts.layers, name=$cmdopts.name)
            if $cmdopts.worldreadable {
                $role = $lib.auth.roles.byname(all)
                $role.addRule(((true), ('view', 'read')), gateiden=$view.iden)
            }
            $lib.print($view.repr())
            $lib.print("View added.")
        ''',
    },
    {
        'name': 'view.del',
        'desc': viewdeldescr,
        'cmdargs': (
            ('iden', {'help': 'Iden of the view to delete.'}),
        ),
        'storm': '''
            $lib.view.del($cmdopts.iden)
            $lib.print(`View deleted: {$cmdopts.iden}`)
        ''',
    },
    {
        'name': 'view.set',
        'desc': 'Set a view option.',
        'cmdargs': (
            ('iden', {'help': 'Iden of the view to modify.'}),
            ('name', {'help': 'The name of the view property to set.'}),
            ('valu', {'help': 'The value to set the view property to.'}),
        ),
        'storm': '''
            $view = $lib.view.get($cmdopts.iden)
            $view.set($cmdopts.name, $cmdopts.valu)
            $lib.print($view.repr())
            $lib.print("View updated.")
        ''',
    },
    {
        'name': 'view.fork',
        'desc': 'Fork a view in the cortex.',
        'cmdargs': (
            ('iden', {'help': 'Iden of the view to fork.'}),
            ('--name', {'default': None, 'help': 'Name for the newly forked view.'}),
        ),
        'storm': '''
            $forkview = $lib.view.get($cmdopts.iden).fork(name=$cmdopts.name)
            $lib.print($forkview.repr())
            $lib.print(`View {$cmdopts.iden} forked to new view: {$forkview.iden}`)
        ''',
    },
    {
        'name': 'view.get',
        'desc': 'Get a view from the cortex.',
        'cmdargs': (
            ('iden', {'nargs': '?',
                      'help': 'Iden of the view to get. If no iden is provided, the main view will be returned.'}),
        ),
        'storm': '''
            $view = $lib.view.get($cmdopts.iden)
            $lib.print($view.repr())
        ''',
    },
    {
        'name': 'view.list',
        'desc': 'List the views in the cortex.',
        'cmdargs': (),
        'storm': '''
            $lib.print("")
            for $view in $lib.view.list() {
                $lib.print($view.repr())
                $lib.print("")
            }
        ''',
    },
    {
        'name': 'view.merge',
        'desc': '''
            Merge a forked view into its parent view.

            The merge runs as a background task that ends by removing the
            forked view and its top layer.
        ''',
        'cmdargs': (
            ('iden', {'help': 'Iden of the view to merge.'}),
        ),
        'storm': '''
            $view = $lib.view.get($cmdopts.iden)
            $view.merge()
            $lib.print(`View merge scheduled: {$cmdopts.iden}`)
        ''',
    },
    {
        'name': 'trigger.add',
        'desc': addtriggerdescr,
        'cmdargs': (
            ('condition', {'help': 'Condition for the trigger.'}),
            ('storm', {'help': 'Storm query for the trigger to execute.'}),
            ('--form', {'help': 'Form to fire on.'}),
            ('--tag', {'help': 'Tag to fire on.'}),
            ('--prop', {'help': 'Property to fire on.'}),
            ('--verb', {'help': 'Edge verb to fire on.'}),
            ('--n2form', {'help': 'The form of the n2 node to fire on.'}),
            ('--async', {'default': False, 'action': 'store_true',
                         'help': 'Make the trigger run in the background.'}),
            ('--disabled', {'default': False, 'action': 'store_true',
                            'help': 'Create the trigger in disabled state.'}),
            ('--name', {'help': 'Human friendly name of the trigger.'}),
            ('--view', {'help': 'The view to add the trigger to.'})
        ),
        'storm': '''
            $opts = $lib.copy($cmdopts)
            // Set valid tdef keys
            $opts.enabled = (not $opts.disabled)
            $opts.help = $lib.undef
            $opts.disabled = $lib.undef
            $trig = $lib.trigger.add($opts)
            $lib.print(`Added trigger: {$trig.iden}`)
        ''',
    },
    {
        'name': 'trigger.del',
        'desc': 'Delete a trigger from the cortex.',
        'cmdargs': (
            ('iden', {'help': 'Any prefix that matches exactly one valid trigger iden is accepted.'}),
        ),
        'storm': '''
            $iden = $lib.trigger.del($cmdopts.iden)
            $lib.print(`Deleted trigger: {$iden}`)
        ''',
    },
    {
        'name': 'trigger.mod',
        'desc': "Modify an existing trigger.",
        'cmdargs': (
            ('iden', {'help': 'Any prefix that matches exactly one valid trigger iden is accepted.'}),
            ('--view', {'help': 'View to move the trigger to.'}),
            ('--storm', {'help': 'New Storm query for the trigger.'}),
            ('--user', {'help': 'User to run the trigger as.'}),
            ('--async', {'help': 'Make the trigger run in the background.'}),
            ('--enabled', {'help': 'Enable the trigger.'}),
            ('--name', {'help': 'Human friendly name of the trigger.'}),
        ),
        'storm': '''
            $iden = $cmdopts.iden
            $edits = $lib.copy($cmdopts)
            $edits.help = $lib.undef
            $edits.iden = $lib.undef
            $iden = $lib.trigger.mod($iden, $edits)
            $lib.print(`Modified trigger: {$iden}`)
        ''',
    },
    {
        'name': 'trigger.list',
        'desc': "List existing triggers in the cortex.",
        'cmdargs': (
            ('--all', {'help': 'List every trigger in every readable view, rather than just the current view.', 'action': 'store_true'}),
        ),
        'storm': '''
            init {
                $conf = ({
                    "columns": [
                        {"name": "creator", "width": 24},
                        {"name": "user", "width": 24},
                        {"name": "iden", "width": 32},
                        {"name": "view", "width": 11},
                        {"name": "en?", "width": 3},
                        {"name": "async?", "width": 6},
                        {"name": "cond", "width": 9},
                        {"name": "object", "width": 32},
                        {"name": "storm query", "newlines": "split"},
                    ],
                    "separators": {
                        "row:outline": false,
                        "column:outline": false,
                        "header:row": "#",
                        "data:row": "",
                        "column": "",
                        },
                })
                $printer = $lib.tabular.printer($conf)
            }

            $triggers = $lib.trigger.list($cmdopts.all)
            if $triggers {
                $lib.print($printer.header())

                for $trig in $triggers {

                    if ($trig.enabled) { $enabled = 'Y' }
                    else { $enabled = 'N' }

                    if ($trig.async) { $async = 'Y' }
                    else { $async = 'N' }

                    $fo = ""
                    if $trig.form { $fo = $trig.form }

                    if $trig.cond.startswith('tag:') {

                        $obj = `{$fo}#{$trig.tag}`

                    } elif $trig.cond.startswith('edge:') {

                        $n2form = $trig.n2form
                        if (not $n2form) { $n2form = '*' }
                        if (not $fo) { $fo = '*' }

                        $obj = `{$fo} -({$trig.verb})> {$n2form}`

                    } else {
                        $pr = ""
                        if $trig.prop {
                            $pr = $trig.prop
                        }

                        if $pr {
                            $obj = $pr
                        } elif $fo {
                            $obj = $fo
                        } else {
                            $obj = '<missing>'
                        }
                    }

                    $row = (
                        $trig.creatorname, $trig.username, $trig.iden, $trig.view,
                        $enabled, $async, $trig.cond, $obj, $trig.storm
                    )
                    $lib.print($printer.row($row))
                }
            } else {
                $lib.print("No triggers found")
            }
        ''',
    },
    {
        'name': 'cron.add',
        'desc': addcrondescr,
        'cmdargs': (
            ('period', {'help': 'The recurrence period for the cron job.'}),
            ('query', {'help': 'Query for the cron job to execute.'}),
            ('--affinity', {'default': None,
                'help': 'AHA service name to preferentially run the cron job on.'}),
            ('--name', {'help': 'An optional name for the cron job.'}),
            ('--iden', {'help': 'Fixed iden to assign to the cron job'}),
            ('--doc', {'help': 'An optional doc string for the cron job.'}),
            ('--view', {'help': 'View to run the cron job against.'}),
        ),
        'storm': '''
            $cron = $lib.cron.add($cmdopts.period,
                                  $cmdopts.query,
                                  affinity=$cmdopts.affinity,
                                  iden=$cmdopts.iden,
                                  view=$cmdopts.view,
                                  doc=$cmdopts.doc,
                                  name=$cmdopts.name)

            $lib.print(`Created cron job: {$cron.iden}`)
        ''',
    },
    {
        'name': 'cron.at',
        'desc': atcrondescr,
        'cmdargs': (
            ('query', {'help': 'Query for the cron job to execute.'}),
            ('--minute', {'help': 'Minute(s) to execute at.'}),
            ('--hour', {'help': 'Hour(s) to execute at.'}),
            ('--day', {'help': 'Day(s) to execute at.'}),
            ('--dt', {'help': 'Datetime(s) to execute at.'}),
            ('--now', {'help': 'Execute immediately.', 'default': False, 'action': 'store_true'}),
            ('--iden', {'help': 'A set iden to assign to the new cron job'}),
            ('--view', {'help': 'View to run the cron job against'}),
            ('--affinity', {'default': None,
                'help': 'AHA service name to preferentially run the cron job on.'}),
        ),
        'storm': '''
            $cron = $lib.cron.at($cmdopts.query,
                                 minute=$cmdopts.minute,
                                 hour=$cmdopts.hour,
                                 day=$cmdopts.day,
                                 dt=$cmdopts.dt,
                                 now=$cmdopts.now,
                                 iden=$cmdopts.iden,
                                 view=$cmdopts.view,
                                 affinity=$cmdopts.affinity)

            $lib.print(`Created cron job: {$cron.iden}`)
        ''',
    },
    {
        'name': 'cron.del',
        'desc': 'Delete a cron job from the cortex.',
        'cmdargs': (
            ('iden', {'help': 'Any prefix that matches exactly one valid cron job iden is accepted.'}),
        ),
        'storm': '''
            $lib.cron.del($cmdopts.iden)
            $lib.print(`Deleted cron job: {$cmdopts.iden}`)
        ''',
    },
    {
        'name': 'cron.mod',
        'desc': modcrondescr,
        'cmdargs': (
            ('iden', {'help': 'Any prefix that matches exactly one valid cron job iden is accepted.'}),
            ('--view', {'help': 'View to move the cron job to.'}),
            ('--storm', {'help': 'New Storm query for the cron job.'}),
            ('--user', {'help': 'New user for the cron job to run as.'}),
            ('--doc', {'help': 'New doc string for the cron job.', 'type': 'str'}),
            ('--name', {'help': 'New name for the cron job.', 'type': 'str'}),
            ('--enabled', {'help': 'True to enable the cron job, False to disable.'}),
            ('--loglevel', {'help': 'New logging level for the cron job.',
                            'choices': list(s_const.LOG_LEVEL_CHOICES.keys())}),
            ('--period', {'help': 'The new recurrence period for the cron job.'}),
        ),
        'storm': '''
            $iden = $cmdopts.iden
            $edits = $lib.copy($cmdopts)
            $edits.help = $lib.undef
            $edits.iden = $lib.undef
            $cdef = $lib.cron.mod($cmdopts.iden, $edits)
            $lib.print(`Modified cron job: {$cdef.iden}`)
        ''',
    },
    {
        'name': 'cron.cleanup',
        'desc': "Delete all completed at jobs",
        'cmdargs': (),
        'storm': '''
            $crons = $lib.cron.list()
            $count = 0

            if $crons {
                for $cron in $crons {
                    if $cron.completed {
                        $lib.cron.del($cron.iden)
                        $count = ($count + 1)
                    }
                }
            }
            $lib.print(`{$count} cron/at jobs deleted.`)
        ''',
    },

    {
        'name': 'cron.list',
        'desc': "List existing cron jobs in the cortex.",
        'cmdargs': (),
        'storm': '''
            init {
                $conf = ({
                    "columns": [
                        {"name": "creator", "width": 24},
                        {"name": "user", "width": 24},
                        {"name": "iden", "width": 10},
                        {"name": "view", "width": 10},
                        {"name": "en?", "width": 3},
                        {"name": "rpt?", "width": 4},
                        {"name": "now?", "width": 4},
                        {"name": "err?", "width": 4},
                        {"name": "# start", "width": 7},
                        {"name": "last start", "width": 16},
                        {"name": "last end", "width": 16},
                        {"name": "query", "newlines": "split"},
                    ],
                    "separators": {
                        "row:outline": false,
                        "column:outline": false,
                        "header:row": "#",
                        "data:row": "",
                        "column": "",
                        },
                })
                $printer = $lib.tabular.printer($conf)
            }
            $crons = $lib.cron.list()
            if $crons {
                $lib.print($printer.header())
                for $cron in $crons {
                    $job = $cron.pprint()
                    $row = (
                        $job.creator, $job.user, $job.idenshort, $job.viewshort, $job.enabled,
                        $job.isrecur, $job.isrunning, $job.iserr, `{$job.startcount}`,
                        $job.laststart, $job.lastend, $job.storm
                    )
                    $lib.print($printer.row($row))
                }
            } else {
                $lib.print("No cron jobs found")
            }
        ''',
    },
    {
        'name': 'cron.stat',
        'desc': "Gives detailed information about a cron job.",
        'cmdargs': (
            ('iden', {'help': 'Any prefix that matches exactly one valid cron job iden is accepted.'}),
        ),
        'storm': '''
            $cron = $lib.cron.get($cmdopts.iden)

            if $cron {
                $job = $cron.pprint()

                $lib.print(`iden:            {$job.iden}`)
                $lib.print(`creator:         {$job.creator}`)
                $lib.print(`user:            {$job.user}`)
                $lib.print(`enabled:         {$job.enabled}`)
                $lib.print(`affinity:        {$job.affinity}`)
                $lib.print(`recurring:       {$job.isrecur}`)
                $lib.print(`# starts:        {$job.startcount}`)
                $lib.print(`# errors:        {$job.errcount}`)
                $lib.print(`last start time: {$job.laststart}`)
                $lib.print(`last end time:   {$job.lastend}`)
                $lib.print(`last result:     {$job.lastresult}`)
                $lib.print(`query:           {$job.query}`)

                if $lib.len($job.lasterrs) {
                    $lib.print('most recent errors:')
                    for $err in $job.lasterrs {
                        $lib.print(`                 {$err}`)
                    }
                }

                if $job.recs {
                    $lib.print('entries:         incunit    incval required')

                    for $rec in $job.recs {
                        $incunit = (`{$rec.incunit}`).ljust(10)
                        $incval = (`{$rec.incval}`).ljust(6)

                        $lib.print(`                 {$incunit} {$incval} {$rec.reqdict}`)
                    }
                } else {
                    $lib.print('entries:         <None>')
                }
            }
        ''',
    },
    {
        'name': 'wget',
        'desc': wgetdescr,
        'cmdargs': (
            ('urls', {'nargs': '*', 'help': 'URLs to download.'}),
            ('--no-ssl-verify', {'default': False, 'action': 'store_true', 'help': 'Ignore SSL certificate validation errors.'}),
            ('--timeout', {'default': 300, 'type': 'int', 'help': 'Configure the timeout for the download operation.'}),
            ('--params', {'default': None, 'help': 'Provide a dict containing url parameters.'}),
            ('--headers', {
                'default': {
                    'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36',
                    'Accept': '*/*',
                    'Accept-Encoding': 'gzip, deflate',
                    'Accept-Language': 'en-US,en;q=0.9',
                },
                'help': 'Provide a Storm dict containing custom request headers.'}),
            ('--no-headers', {'default': False, 'action': 'store_true',
                              'help': 'Do NOT use the browser-mimicking default headers above. The Cortex\'s '
                                       'own default User-Agent is sent instead unless one is set with --headers.'}),
        ),
        'storm': '''
        init {
            $count = (0)

            $params = $cmdopts.params
            $headers = $cmdopts.headers
            if $cmdopts.no_headers { $headers = (null) }
        }

        $ssl = ({"verify": (not $cmdopts.no_ssl_verify)})
        $timeout = $cmdopts.timeout

        if $node {
            $count = ($count + 1)
            if $cmdopts.urls {
                $urls = $cmdopts.urls
            } else {
                if ($node.form != "inet:url") {
                    $lib.warn("wget can only take inet:url nodes as input without args.")
                    $lib.exit()
                }
                $urls = ($node.value,)
            }
            for $url in $urls {
                -> { yield $lib.axon.urlfile($url, params=$params, headers=$headers, ssl=$ssl, timeout=$timeout) }
            }
        }

        if ($count = 0) {
            for $url in $cmdopts.urls {
                yield $lib.axon.urlfile($url, params=$params, headers=$headers, ssl=$ssl, timeout=$timeout)
            }
        }
        ''',
    },
    {
        'name': 'nodes.import',
        'desc': 'Import a nodes file hosted at a URL into the cortex. Yields created nodes.',
        'cmdargs': (
            ('urls', {'nargs': '*', 'help': 'URL(s) to fetch nodes file from'}),
            ('--no-ssl-verify', {'default': False, 'action': 'store_true', 'help': 'Ignore SSL certificate validation errors.'}),
        ),
        'storm': '''
        init {
            $count = (0)
            function fetchnodes(url, ssl) {
                $resp = $lib.inet.http.get($url, ssl=$ssl)
                if ($resp.code = 200) {
                    $nodes = ()
                    for $valu in $resp.msgpack() {
                        $nodes.append($valu)
                    }
                    yield $lib.feed.genr($nodes, (true))
                } else {
                    $lib.exit(`nodes.import got HTTP error code: {$resp.code} for {$url}`)
                }
            }
        }

        $ssl = ({"verify": (not $cmdopts.no_ssl_verify)})

        if $node {
            $count = ($count + 1)
            if ($node.form != "inet:url") {
                $lib.exit("nodes.import can only take inet:url nodes as input without args")
            }
            $inurls = ($node.value,)
            for $url in $inurls {
                -> { yield $fetchnodes($url, $ssl) }
            }
        }

        if ($count = 0) {
            for $url in $cmdopts.urls {
                for $valu in $fetchnodes($url, $ssl) {
                    yield $valu
                }
            }
        }

        ''',
    },
    {
        'name': 'note.add',
        'desc': 'Add a new meta:note node and link it to the inbound nodes using an -(about)> edge.',
        'cmdargs': (
            ('text', {'type': 'str', 'help': 'The note text to add to the nodes.'}),
            ('--type', {'type': 'str', 'help': 'The note type.'}),
            ('--yield', {'default': False, 'action': 'store_true',
                'help': 'Yield the newly created meta:note node.'}),
        ),
        'storm': '''
            init {
                function addNoteNode(text, type) {
                    if $type { $type = $lib.cast(meta:note:type:taxonomy, $type) }
                    [ meta:note=*
                        :text=$text
                        :creator={[ syn:user=$lib.auth.users.get().iden ]}
                        :created=.created
                        :updated=.created ]
                    if $type {[ :type=$type ]}
                    return($node)
                }

                $yield = $cmdopts.yield
                $note = $addNoteNode($cmdopts.text, $cmdopts.type)
            }

            [ <(about)+ { yield $note } ]

            if $yield { spin }
            if $yield { yield $note }
        ''',
    },
    {
        'name': 'uptime',
        'desc': 'Print the uptime for the Cortex or a connected service.',
        'cmdargs': (
            ('name', {'type': 'str', 'nargs': '?',
                      'help': 'The name, or iden, of the service (if not provided defaults to the Cortex).'}),
        ),
        'storm': '''
            $resp = $lib.cell.uptime(name=$cmdopts.name)
            $uptime = $lib.model.type(duration).repr($resp.uptime)
            $starttime = $lib.time.format($resp.starttime, "%Y-%m-%d %H:%M:%S")
            $lib.print(`up {$uptime} (since {$starttime})`)
        ''',
    },
)

def deprmesg(name, depritem):
    if (mesg := depritem.get('mesg')) is not None:
        return f'"{name}" is deprecated: {mesg}'

    if (eolvers := depritem.get('eolvers')) is not None:
        return f'"{name}" is deprecated and will be removed in {eolvers}.'

    eoldate = depritem.get('eoldate')
    return f'"{name}" is deprecated and will be removed on {eoldate}.'

@s_cache.memoize(size=1024)
def queryhash(text):
    return s_common.queryhash(text)

class DmonManager(s_base.Base):
    '''
    Manager for StormDmon objects.
    '''
    async def __anit__(self, core):
        await s_base.Base.__anit__(self)
        self.core = core
        self.dmons = {}
        self.enabled = False

        self.onfini(self._finiAllDmons)

    async def _finiAllDmons(self):
        await asyncio.gather(*[dmon.fini() for dmon in self.dmons.values()])

    async def _stopAllDmons(self):
        futs = [dmon.stop() for dmon in self.dmons.values()]
        if not futs:
            return
        logger.debug(f'Stopping [{len(futs)}] Dmons')
        await asyncio.gather(*futs)
        logger.debug('Stopped Dmons')

    async def addDmon(self, iden, ddef):
        dmon = await StormDmon.anit(self.core, iden, ddef)
        self.dmons[iden] = dmon
        if self.enabled and ddef.get('enabled', True):
            await dmon.run()
        return dmon

    def getDmonRunlog(self, iden):
        dmon = self.dmons.get(iden)
        if dmon is not None:
            return dmon._getRunLog()
        return ()

    def getDmon(self, iden):
        return self.dmons.get(iden)

    def getDmonDef(self, iden):
        dmon = self.dmons.get(iden)
        if dmon:
            return dmon.pack()

    def getDmonDefs(self):
        return list(d.pack() for d in self.dmons.values())

    async def popDmon(self, iden):
        '''Remove the dmon and fini it if its exists.'''
        dmon = self.dmons.pop(iden, None)
        if dmon:
            await dmon.fini()

    async def start(self):
        '''
        Start all the dmons.
        '''
        if self.enabled or self.core.safemode:
            return
        dmons = list(self.dmons.values())
        if not dmons:
            self.enabled = True
            return
        logger.debug('Starting Dmons')
        for dmon in dmons:
            if dmon.enabled:
                await dmon.run()

        self.enabled = True
        logger.debug('Started Dmons')

    async def stop(self):
        '''
        Stop all the dmons.
        '''
        if not self.enabled:
            return
        await self._stopAllDmons()
        self.enabled = False

class StormDmon(s_base.Base):
    '''
    A background storm runtime which is restarted by the cortex.
    '''
    async def __anit__(self, core, iden, ddef):

        await s_base.Base.__anit__(self)

        self.core = core
        self.iden = iden
        self.ddef = ddef

        self.task = None
        self.enabled = ddef.get('enabled')
        self.user = core.auth.user(ddef.get('user'))

        self.count = 0
        self.status = 'initialized'
        self.err_evnt = asyncio.Event()
        self.runlog = collections.deque((), 2000)

        self.onfini(self.stop)

    async def stop(self):
        logger.debug(f'Stopping Dmon {self.iden}', extra=self.core.getLogExtra(iden=self.iden))
        if self.task is not None:
            self.task.cancel()
        self.task = None
        self.status = 'stopped'
        logger.debug(f'Stopped Dmon {self.iden}', extra=self.core.getLogExtra(iden=self.iden))

    async def run(self):
        if self.task:  # pragma: no cover
            raise s_exc.SynErr(mesg=f'Dmon - {self.iden} - has a current task and cannot start a new one.',
                               extra=self.core.getLogExtra(iden=self.iden))
        self.task = self.schedCoro(self.dmonloop())

    async def bump(self):
        await self.stop()
        if self.enabled:
            await self.run()

    def pack(self):
        retn = dict(self.ddef)
        retn['count'] = self.count
        retn['status'] = self.status
        retn['err'] = self.err_evnt.is_set()
        return retn

    def _runLogAdd(self, mesg):
        self.runlog.append((s_common.now(), mesg))

    def _getRunLog(self):
        return list(self.runlog)

    async def dmonloop(self):

        logger.debug(f'Starting Dmon {self.iden}', extra=self.core.getLogExtra(iden=self.iden))

        s_scope.set('user', self.user)
        s_scope.set('storm:dmon', self.iden)

        text = self.ddef.get('storm')
        opts = self.ddef.get('stormopts', {})

        vars = await s_stormtypes.toprim(opts.get('vars', {}), use_list=True)
        vars.setdefault('auto', {'iden': self.iden, 'type': 'dmon'})
        opts['vars'] = vars

        viewiden = opts.get('view')

        query = await self.core.getStormQuery(text, mode=opts.get('mode', 'storm'))

        info = {'iden': self.iden, 'name': self.ddef.get('name', 'storm dmon'), 'view': viewiden}

        await self.core.boss.promote('storm:dmon', user=self.user, info=info, background=True)

        def dmonPrint(evnt):
            self._runLogAdd(evnt)
            mesg = evnt[1].get('mesg', '')
            logger.info(f'Dmon - {self.iden} - {mesg}', extra=self.core.getLogExtra(iden=self.iden))

        def dmonWarn(evnt):
            self._runLogAdd(evnt)
            mesg = evnt[1].get('mesg', '')
            logger.warning(f'Dmon - {self.iden} - {mesg}', extra=self.core.getLogExtra(iden=self.iden))

        while not self.isfini:

            if self.user.info.get('locked'):
                self.status = 'fatal error: user locked'
                logger.warning(f'Dmon user is locked. Stopping Dmon {self.iden}.',
                               extra=self.core.getLogExtra(iden=self.iden))
                return

            view = self.core.getView(viewiden, user=self.user)
            if view is None:
                self.status = 'fatal error: invalid view'
                logger.warning(f'Dmon View is invalid. Stopping Dmon {self.iden}.',
                               extra=self.core.getLogExtra(iden=self.iden))
                return

            try:

                self.status = 'running'
                async with await Runtime.anit(query, view, opts=opts, user=self.user) as runt:
                    runt.bus.on('warn', dmonWarn)
                    runt.bus.on('print', dmonPrint)
                    self.err_evnt.clear()

                    async for nodepath in runt.execute():
                        # all storm tasks yield often to prevent latency
                        self.count += 1
                        await asyncio.sleep(0)

                    logger.warning(f'Dmon query exited: {self.iden}', extra=self.core.getLogExtra(iden=self.iden))

                    self.status = 'sleeping'

            except s_stormctrl.StormExit:
                self.status = 'sleeping'

            except asyncio.CancelledError:
                self.status = 'stopped'
                raise

            except Exception as e:
                self._runLogAdd(('err', s_common.excinfo(e)))
                logger.exception(f'Dmon error ({self.iden})', extra=self.core.getLogExtra(iden=self.iden))
                self.status = f'error: {e}'
                self.err_evnt.set()

            # bottom of the loop... wait it out
            await self.waitfini(timeout=1)

class TagCaches(dict):
    '''
    A per-query collection of syn:tag caches keyed by View, each built on first
    access (a key-aware defaultdict).
    '''
    def __missing__(self, view):
        cache = view.getTagCache()
        self[view] = cache
        return cache

class Runtime(s_base.Base):
    '''
    A Runtime represents the instance of a running query.
    '''
    # the context of the Storm class method call whose body this runtime runs
    methctx = None

    async def __anit__(self, query, view, opts=None, user=None, root=None, bus=None):

        await s_base.Base.__anit__(self)

        if opts is None:
            opts = {}

        if bus is None:
            bus = self
            bus._warnonce_keys = set()
            self.onfini(bus)

        self.bus = bus
        self.vars = {}

        # sub-runtimes share the node:opts selector setting of the query they run within
        if bus is not self:
            self.doselector = bus.doselector
        elif (nopts := opts.get('node:opts')) is not None:
            self.doselector = nopts.get('selector', False)
        else:
            self.doselector = False

        # the Storm class instances which declare __storm_fini() and which this
        # runtime finalizes when torn down, if it is the bus of a query.
        self.stormobjs = {}

        self.ctors = {
            'lib': s_stormtypes.LibBase,
        }

        self.opts = opts
        self.view = view
        self.user = user
        self.debug = opts.get('debug', False)
        self.asroot = False

        self.root = root
        self.funcscope = False

        # the Storm module this runtime runs, set for a module import. See getModName().
        self.modname = None

        self.query = query

        self.readonly = opts.get('readonly', False)
        self.model = view.core.getDataModel()

        # per-view syn:tag caches, built on first access.
        self.tagcaches = TagCaches()

        self.task = asyncio.current_task()
        self.emitq = None
        self.storm_origin = None

        self.inputs = []    # [synapse.lib.node.Node(), ...]

        self.iden = s_common.guid()

        varz = self.opts.get('vars')
        if varz is not None:
            for valu in varz.values():
                if isinstance(valu, s_base.Base):
                    valu.incref()
            self.vars.update(varz)

        self._initRuntVars(query)

        self.proxies = {}

        self.onfini(self._onRuntFini)

    def _initRuntVars(self, query):

        # declare path builtins as non-runtsafe
        self.runtvars = {
            'node': False,
            'path': False,
        }

        # inherit runtsafe vars from our root
        if self.root is not None:
            self.runtvars.update(self.root.runtvars)
            self.runtvars.update({k: True for k in self.root.getScopeVars().keys()})

        # all vars/ctors are de-facto runtsafe
        self.runtvars.update({k: True for k in self.vars.keys()})
        self.runtvars.update({k: True for k in self.ctors.keys()})

        # per-runtime runtsafe classification within each exec block
        self.execvars = {}

        self._loadRuntVars(query)

    async def keepalive(self, period):
        while not await self.waitfini(period):
            await self.bus.fire('ping')

    def getScopeVars(self):
        '''
        Return a dict of all the vars within this and all parent scopes.
        '''
        varz = {}
        if self.root:
            varz.update(self.root.getScopeVars())

        varz.update(self.vars)
        return varz

    async def emitter(self):

        self.emitq = asyncio.Queue(maxsize=1)
        async def fill():
            try:
                async for item in self.execute():
                    await asyncio.sleep(0)
                await self.emitq.put((False, None))

            except asyncio.CancelledError: # pragma: no cover
                raise

            except s_stormctrl.StormStop:
                await self.emitq.put((False, None))

            except Exception as e:
                await self.emitq.put((False, e))

        self.schedCoro(fill())

        async def genr():

            async with self:
                while not self.isfini:
                    ok, item = await self.emitq.get()
                    if ok:
                        yield item
                        self.emitevt.set()
                        continue

                    if not ok and item is None:
                        return

                    raise item

        self.emitevt = asyncio.Event()
        return genr()

    async def emit(self, item):
        if self.emitq is None:
            mesg = 'Cannot emit from outside of an emitter function'
            raise s_exc.StormRuntimeError(mesg=mesg)

        self.emitevt.clear()
        await self.emitq.put((True, item))
        await self.emitevt.wait()

    async def fini(self):

        # finalize Storm class instances before we are marked fini, so that the
        # messages their __storm_fini() methods produce still reach the caller.
        # we are always torn down, even if their __storm_fini() code is cancelled.
        try:
            if not self.isfini and self._wouldfini():
                await self.finiStormObjs()

        finally:
            retn = await s_base.Base.fini(self)

        return retn

    def getMethCtx(self, methnode):
        '''
        Return the context of the running call of the given Storm class method.

        The context is found by walking up the runtime tree from this runtime, so
        that it is only reachable from code written within the method body.
        '''
        runt = self
        while runt is not None:

            ctx = runt.methctx
            if ctx is not None and ctx.methnode is methnode:

                if not ctx.active:
                    mesg = (f'{ctx.clss.name}.{methnode.name}() has returned, so its $self '
                            'and $super may no longer be used.')
                    raise s_exc.StormRuntimeError(mesg=mesg, name=methnode.name)

                ctx.obj.reqLive()

                return ctx

            runt = runt.root

        mesg = '$self and $super may only be used by a running Storm class method.'
        raise s_exc.StormRuntimeError(mesg=mesg)

    def addStormObj(self, obj):
        '''
        Track a Storm class instance to be finalized when this runtime is torn down.
        '''
        self.stormobjs[id(obj)] = obj

    def popStormObj(self, obj):
        '''
        Stop tracking a Storm class instance which was explicitly finalized.
        '''
        self.stormobjs.pop(id(obj), None)

    async def finiStormObjs(self):
        '''
        Finalize the tracked Storm class instances, most recently constructed first.

        A command such as view.exec or runas calls this while its event
        forwarding is still installed, so that __storm_fini() output reaches
        the caller before the sub runtime is torn down.
        '''
        while self.stormobjs:
            _, obj = self.stormobjs.popitem()
            await obj.fini()

    async def _onRuntFini(self):
        # fini() any Base objects constructed by this runtime
        for valu in list(self.vars.values()):
            if isinstance(valu, s_base.Base):
                await valu.fini()

    async def reqGateKeys(self, gatekeys):
        if self.asroot:
            return
        await self.view.core.reqGateKeys(gatekeys)

    def userCanReadLayer(self, layriden):
        # A layer is readable if the user can read any view it is a member of.
        # There is no standalone layer read permission: a user who can read a
        # view can switch to it and lift from all of its layers anyway.
        if self.asroot:
            return True

        return self.view.core.userCanReadLayer(self.user, layriden)

    async def reqUserCanReadLayer(self, layriden):

        if self.userCanReadLayer(layriden):
            return

        mesg = f'User ({self.user.name}) can not read layer.'
        raise s_exc.AuthDeny(mesg=mesg, user=self.user.iden, username=self.user.name)

    async def dyncall(self, iden, todo, gatekeys=()):
        # bypass all perms checks if we are running asroot
        if self.asroot:
            gatekeys = ()
        return await self.view.core.dyncall(iden, todo, gatekeys=gatekeys)

    async def dyniter(self, iden, todo, gatekeys=()):
        # bypass all perms checks if we are running asroot
        if self.asroot:
            gatekeys = ()
        async for item in self.view.core.dyniter(iden, todo, gatekeys=gatekeys):
            yield item

    async def getStormQuery(self, text):
        return await self.view.core.getStormQuery(text)

    async def getTeleProxy(self, url, **opts):

        flat = tuple(sorted(opts.items()))
        prox = self.proxies.get((url, flat))
        if prox is not None:
            return prox

        prox = await s_telepath.openurl(url, reqvalidcert=self.view.core.reqValidCert, **opts)

        self.proxies[(url, flat)] = prox
        self.bus.onfini(prox.fini)

        return prox

    def isRuntVar(self, name):
        return bool(self.runtvars.get(name))

    async def printf(self, mesg):
        await self.bus.fire('print', mesg=mesg)

    async def warn(self, mesg, log=True, **info):
        if log:
            logger.warning(mesg)
        await self.bus.fire('warn', mesg=mesg, **info)

    async def warnonce(self, mesg, log=True, **info):
        if mesg in self.bus._warnonce_keys:
            return
        self.bus._warnonce_keys.add(mesg)
        await self.warn(mesg, log, **info)

    def cancel(self):
        self.task.cancel()

    def initPath(self, node):
        return s_node.Path(dict(self.vars), node)

    def getOpt(self, name, defval=None):
        return self.opts.get(name, defval)

    def setOpt(self, name, valu):
        self.opts[name] = valu

    def getVar(self, name, defv=None):

        item = self.vars.get(name, s_common.novalu)
        if item is not s_common.novalu:
            return item

        ctor = self.ctors.get(name)
        if ctor is not None:
            item = ctor(self)
            self.vars[name] = item
            return item

        if self.root is not None:
            valu = self.root.getVar(name, defv=s_common.novalu)
            if valu is not s_common.novalu:
                return valu

        return defv

    def _isRootScope(self, name):
        if self.root is None:
            return False
        if not self.funcscope:
            return True
        if name in self.root.vars:
            return True
        return self.root._isRootScope(name)

    async def _setVar(self, name, valu):

        oldv = self.vars.get(name, s_common.novalu)
        if oldv is valu:
            return

        if isinstance(oldv, s_base.Base):
            await oldv.fini()

        if isinstance(valu, s_base.Base):
            valu.incref()

        self.vars[name] = valu

    async def setVar(self, name, valu):

        if name in self.ctors or name in self.vars:
            await self._setVar(name, valu)
            return

        if self._isRootScope(name):
            return await self.root.setVar(name, valu)

        await self._setVar(name, valu)
        return

    async def popVar(self, name):

        if name not in self.vars and self._isRootScope(name):
            return await self.root.popVar(name)

        oldv = self.vars.pop(name, s_common.novalu)
        if isinstance(oldv, s_base.Base):
            await oldv.fini()

        return oldv

    def addInput(self, node):
        '''
        Add a Node() object as input to the query runtime.
        '''
        self.inputs.append(node)

    async def getInput(self):

        for node in self.inputs:
            yield node, self.initPath(node)

        for ndef in self.opts.get('ndefs', ()):

            node = await self.view.getNodeByNdef(ndef)
            if node is not None:
                yield node, self.initPath(node)

            elif (rform := self.model.form(ndef[0])) is not None and rform.isrunt:
                async for node in self.view.nodesByPropValu(ndef[0], '=', ndef[1]):
                    yield node, self.initPath(node)

        for nid in self.opts.get('nids', ()):
            if (intnid := s_common.intify(nid)) is None:
                raise s_exc.BadTypeValu(mesg=f'Node IDs must be integers, got: {nid}', valu=nid)

            node = await self.view.getNodeByNid(s_common.int64en(intnid))
            if node is not None:
                yield node, self.initPath(node)

    def layerConfirm(self, perms):
        if self.asroot:
            return
        return self.user.confirm(perms, gateiden=self.view.wlyr.iden)

    def isAdmin(self, gateiden=None):
        if self.asroot:
            return True
        return self.user.isAdmin(gateiden=gateiden)

    def reqAdmin(self, gateiden=None, mesg=None):
        if not self.asroot:
            self.user.reqAdmin(gateiden=gateiden, mesg=mesg)

    def confirm(self, perms, gateiden=None, default=None):
        '''
        Raise AuthDeny if the user doesn't have the permission.

        Notes:
            An elevated runtime with asroot=True will always return True.

        Args:
            perms (tuple): The permission tuple.
            gateiden (str): The gateiden.
            default (bool): The default value.

        Returns:
            True: If the permission is allowed.

        Raises:
            AuthDeny: If the user does not have the permission.
        '''
        if self.asroot:
            return

        if default is None:
            default = self.view.core.getPermDefault(perms)

        return self.user.confirm(perms, gateiden=gateiden, default=default)

    def allowed(self, perms, gateiden=None, default=None):
        if self.asroot:
            return True

        if default is None:
            default = self.view.core.getPermDefault(perms)

        return self.user.allowed(perms, gateiden=gateiden, default=default)

    def confirmPropSet(self, prop, layriden=None):
        if self.asroot:
            return

        if layriden is None:
            layriden = self.view.wlyr.iden

        self.user.confirm(prop.setperm, gateiden=layriden)

    def confirmPropDel(self, prop, layriden=None):
        if self.asroot:
            return

        if layriden is None:
            layriden = self.view.wlyr.iden

        self.user.confirm(prop.delperm, gateiden=layriden)

    def confirmEasyPerm(self, item, perm, mesg=None):
        if not self.asroot:
            self.view.core._reqEasyPerm(item, self.user, perm, mesg=mesg)

    def allowedEasyPerm(self, item, perm):
        if self.asroot:
            return True
        return self.view.core._hasEasyPerm(item, self.user, perm)

    def _loadRuntVars(self, query):
        # do a quick pass to determine which vars are per-node.
        for oper in query.kids:
            for name, isrunt in oper.getRuntVars(self):
                # once runtsafe, always runtsafe
                if self.runtvars.get(name):
                    continue
                self.runtvars[name] = isrunt

    def setGraph(self, gdef):
        if self.root is not None:
            self.root.setGraph(gdef)
        else:
            self.opts['graph'] = gdef

    def getGraph(self):
        if self.root is not None:
            return self.root.getGraph()
        return self.opts.get('graph')

    async def execute(self, genr=None):
        try:

            async with contextlib.aclosing(self.query.iterNodePaths(self, genr=genr)) as nodegenr:
                nodegenr, empty = await s_ast.pullone(nodegenr)

                if empty:
                    return

                rules = self.opts.get('graph')
                if rules not in (False, None):
                    if rules is True:
                        rules = {'degrees': None, 'refs': True}
                    elif isinstance(rules, str):
                        rules = await self.view.core.getStormGraph(rules)

                    subgraph = s_ast.SubGraph(rules)
                    nodegenr = subgraph.run(self, nodegenr)

                async for item in nodegenr:
                    yield item

        except RecursionError as e:
            mesg = 'Maximum Storm pipeline depth exceeded.'
            raise s_exc.RecursionLimitHit(mesg=mesg, query=self.query.text) from e

    async def _joinEmbedStor(self, storage, embeds):
        for nodepath, relprops in embeds.items():

            await asyncio.sleep(0)

            if (nid := relprops.get('$nid')) is None:
                continue

            nid = s_common.int64en(nid)

            stor = await self.view.getStorNodes(nid)
            for relprop in relprops.keys():

                await asyncio.sleep(0)

                if not relprop or relprop[0] == '$':
                    continue

                ismeta = relprop[0] == '.'

                for idx, layrstor in enumerate(stor):

                    await asyncio.sleep(0)

                    if ismeta:
                        metaname = relprop[1:]
                        meta = layrstor.get('meta')
                        if not meta:
                            continue

                        if metaname not in meta:
                            continue

                        valu = meta[metaname]

                    else:
                        props = layrstor.get('props')
                        if not props:
                            continue

                        if relprop not in props:
                            continue

                        valu = props[relprop]

                    if (storembeds := storage[idx].get('embeds')) is None:
                        storembeds = storage[idx]['embeds'] = {}

                    storembeds[f'{nodepath}::{relprop}'] = valu

    async def iterStormPodes(self):
        '''
        Yield packed node tuples for the given storm query text.
        '''
        dorepr = False
        dolink = False

        info = {'mode': self.opts.get('mode', 'storm'), 'view': self.view.iden}
        self.view.core._logStormQuery(self.query.text, self.user, info=info, meta=self.opts.get('meta'))

        nodeopts = self.opts.get('node:opts', {})

        # { form: { nodepath: ( relprop, ... ) } }
        embeds = nodeopts.get('embeds')
        dorepr = nodeopts.get('repr', False)
        dolink = nodeopts.get('links', False)
        virts = nodeopts.get('virts', False)
        storage = nodeopts.get('storage', False)

        async for node, path in self.execute():

            pode = node.pack(dorepr=dorepr, virts=virts)
            pode[1]['path'] = await path.pack()

            if path.display:
                pode[1]['display'] = path.display

            if (nodedata := path.getData(node.nid)) is not None:
                pode[1]['nodedata'] = nodedata

            if dolink:
                pode[1]['links'] = path.links

            if self.doselector and (selector := path.selector) is not None:
                pode[1]['selector'] = {'type': selector[0], 'name': selector[1]}

            if storage:
                pode[1]['storage'] = await node.getStorNodes()

            if embeds is not None:
                embdef = embeds.get(node.form.name)
                if embdef is not None:
                    pode[1]['embeds'] = await node.getEmbeds(embdef)
                    if storage:
                        await self._joinEmbedStor(pode[1]['storage'], pode[1]['embeds'])
            yield pode

    async def _viewFromOpts(self, opts):

        view = self.view

        if opts is not None:

            viewiden = opts.get('view')
            if viewiden is not None:

                view = self.view.core.views.get(viewiden)
                if view is None:
                    raise s_exc.NoSuchView(mesg=f'No such view iden={viewiden}', iden=viewiden)

                self.confirm(('view', 'read'), gateiden=viewiden)

        return view

    @contextlib.asynccontextmanager
    async def getSubRuntime(self, query, opts=None):
        '''
        Yield a runtime with shared scope that will populate changes upward.
        '''
        async with await self.initSubRuntime(query, opts=opts) as runt:
            yield runt

    async def initSubRuntime(self, query, opts=None, bus=None):
        '''
        Construct and return sub-runtime with a shared scope.
        ( caller must fini )
        '''
        view = await self._viewFromOpts(opts)

        if bus is None:
            bus = self.bus

        runt = await Runtime.anit(query, view, user=self.user, opts=opts, root=self, bus=bus)
        if self.debug:
            runt.debug = True
        runt.asroot = self.asroot
        runt.readonly = self.readonly

        return runt

    @contextlib.asynccontextmanager
    async def getCmdRuntime(self, query, opts=None):
        '''
        Yield a runtime with proper scoping for use in executing a pure storm command.
        '''
        async with await Runtime.anit(query, self.view, user=self.user, opts=opts, bus=self.bus) as runt:
            if self.debug:
                runt.debug = True
            runt.asroot = self.asroot
            runt.readonly = self.readonly
            yield runt

    def getModName(self, query):
        '''
        Return the module which declared query (a class's root AST), or None.

        A module runtime whose own query is that root is the module the class
        belongs to. Matching the declaring source, not the call chain, keeps
        foreign Storm ( macro, storm.exec, $lib.storm.eval ) from being a module.
        '''
        runt = self
        while runt is not None:

            if runt.modname is not None and runt.query is query:
                return runt.modname

            runt = runt.root

        return None

    async def getModRuntime(self, query, opts=None):
        '''
        Construct a non-context managed runtime for use in module imports.
        '''
        runt = await Runtime.anit(query, self.view, user=self.user, opts=opts, bus=self.bus)
        if self.debug:
            runt.debug = True
        runt.asroot = self.asroot
        runt.readonly = self.readonly
        return runt

    async def storm(self, text, opts=None, genr=None):
        '''
        Execute a storm runtime which inherits from this storm runtime.
        '''
        if opts is None:
            opts = {}
        query = await self.view.core.getStormQuery(text)
        async with self.getSubRuntime(query, opts=opts) as runt:
            async for item in runt.execute(genr=genr):
                await asyncio.sleep(0)
                yield item

class Parser:

    def __init__(self, prog=None, descr=None, root=None, model=None, cdef=None):

        if root is None:
            root = self

        if model is None:
            model = s_datamodel.getBaseModel()
        self.model = model

        self.prog = prog
        # a description carries whatever leading indentation is common to all of
        # its lines into the help text, where it renders indented in the generated
        # command reference and in the interactive help. A docstring declared in
        # Python is the common case, but a package yaml can carry one too.
        if descr is not None:
            descr = textwrap.dedent(descr).strip()

        self.descr = descr
        self.cdef = cdef or {}

        self.exc = None

        self.root = root
        self.exited = False
        self.mesgs = []
        self.deprs = {}

        self.optargs = {}
        self.posargs = []
        self.allargs = []

        self.reqopts = []

        self.add_argument('--help', '-h', action='store_true', default=False, help='Display the command usage.')

    def add_argument(self, *names, **opts):

        assert len(names)

        argtype = opts.get('type')
        if argtype is not None and argtype not in s_schemas.datamodel_basetypes:
            mesg = f'Argument type "{argtype}" is not a valid model type name'
            raise s_exc.BadArg(mesg=mesg, argtype=str(argtype))

        choices = opts.get('choices')
        if choices is not None and opts.get('action') in ('store_true', 'store_false'):
            mesg = 'Argument choices are not supported when action is store_true or store_false'
            raise s_exc.BadArg(mesg=mesg, argtype=str(argtype))

        dest = self._get_dest(names)
        opts.setdefault('dest', dest)
        self.allargs.append((names, opts))

        if opts.get('required'):
            self.reqopts.append((names, opts))

        for name in names:
            self._add_arg(name, opts)

    def _get_dest(self, names):
        names = [n.strip('-').replace('-', '_') for n in names]
        names = list(sorted(names, key=lambda x: len(x)))
        return names[-1]

    def _printf(self, *msgs):
        self.mesgs.extend(msgs)

    def _add_arg(self, name, opts):

        if name.startswith('-'):
            self.optargs[name] = opts
            return

        self.posargs.append((name, opts))

    def _is_opt(self, valu):
        if not isinstance(valu, str):
            return False
        return self.optargs.get(valu) is not None

    async def parse_args(self, argv):

        posargs = []
        todo = collections.deque(argv)

        opts = {}

        while todo:

            item = todo.popleft()

            # non-string args must be positional or nargs to an optarg
            if not isinstance(item, str):
                posargs.append(item)
                continue

            argdef = self.optargs.get(item)
            if argdef is None:
                posargs.append(item)
                continue

            dest = argdef.get('dest')

            if (deprecated := argdef.get('deprecated')) is not None:
                self.deprs[item] = deprecated

            oact = argdef.get('action', 'store')
            if oact == 'store_true':
                opts[dest] = True
                continue

            if oact == 'store_false':
                opts[dest] = False
                continue

            if oact == 'append':

                vals = opts.get(dest)
                if vals is None:
                    vals = opts[dest] = []

                fakeopts = {}
                if not await self._get_store(item, argdef, todo, fakeopts):
                    return

                vals.append(fakeopts.get(dest))
                continue

            assert oact == 'store'
            if not await self._get_store(item, argdef, todo, opts):
                return

        # check for help before processing other args
        if opts.pop('help', None):
            mesg = None
            if opts or posargs:
                mesg = f'Extra arguments and flags are not supported with the help flag: {self.prog} {" ".join(argv)}'
            self.help(mesg)
            return

        # process positional arguments
        todo = collections.deque(posargs)

        for name, argdef in self.posargs:
            if not await self._get_store(name, argdef, todo, opts):
                return

        if todo:
            delta = len(posargs) - len(todo)
            mesg = f'Expected {delta} positional arguments. Got {len(posargs)}: {posargs!r}'
            self.help(mesg)
            return

        for _, argdef in self.allargs:
            if 'default' in argdef:
                opts.setdefault(argdef['dest'], argdef['default'])

        for names, argdef in self.reqopts:
            dest = argdef.get('dest')
            if dest not in opts:
                namestr = ','.join(names)
                mesg = f'Missing a required option: {namestr}'
                self.help(mesg)
                return

        retn = argparse.Namespace()

        [setattr(retn, name, valu) for (name, valu) in opts.items()]

        return retn

    async def _get_store(self, name, argdef, todo, opts):

        dest = argdef.get('dest')
        nargs = argdef.get('nargs')
        argtype = argdef.get('type')
        choices = argdef.get('choices')

        vals = []
        if nargs is None:

            if not todo or self._is_opt(todo[0]):
                if name.startswith('-'):
                    mesg = f'An argument is required for {name}.'
                else:
                    mesg = f'The argument <{name}> is required.'
                return self.help(mesg)

            valu = todo.popleft()
            if argtype is not None:
                try:
                    valu = (await self.model.type(argtype).norm(valu))[0]
                except Exception:
                    mesg = f'Invalid value for type ({argtype}): {valu}'
                    return self.help(mesg=mesg)

            if choices is not None and valu not in choices:
                marg = name if name.startswith('-') else f'<{name}>'
                cstr = ', '.join(str(c) for c in choices)
                mesg = f'Invalid choice for argument {marg} (choose from: {cstr}): {valu}'
                return self.help(mesg=mesg)

            opts[dest] = valu
            return True

        if nargs == '?':

            opts.setdefault(dest, argdef.get('default'))

            if todo and not self._is_opt(todo[0]):

                valu = todo.popleft()
                if argtype is not None:
                    try:
                        valu = (await self.model.type(argtype).norm(valu))[0]
                    except Exception:
                        mesg = f'Invalid value for type ({argtype}): {valu}'
                        return self.help(mesg=mesg)

                if choices is not None and valu not in choices:
                    marg = name if name.startswith('-') else f'<{name}>'
                    cstr = ', '.join(str(c) for c in choices)
                    mesg = f'Invalid choice for argument {marg} (choose from: {cstr}): {valu}'
                    return self.help(mesg=mesg)

                opts[dest] = valu

            return True

        if nargs in ('*', '+'):

            while todo and not self._is_opt(todo[0]):

                valu = todo.popleft()

                if argtype is not None:
                    try:
                        valu = (await self.model.type(argtype).norm(valu))[0]
                    except Exception:
                        mesg = f'Invalid value for type ({argtype}): {valu}'
                        return self.help(mesg=mesg)

                if choices is not None and valu not in choices:
                    marg = name if name.startswith('-') else f'<{name}>'
                    cstr = ', '.join(str(c) for c in choices)
                    mesg = f'Invalid choice for argument {marg} (choose from: {cstr}): {valu}'
                    return self.help(mesg=mesg)

                vals.append(valu)

            if nargs == '+' and len(vals) == 0:
                mesg = f'At least one argument is required for {name}.'
                return self.help(mesg)

            opts[dest] = vals
            return True

        for _ in range(nargs):

            if not todo or self._is_opt(todo[0]):
                mesg = f'{nargs} arguments are required for {name}.'
                return self.help(mesg)

            valu = todo.popleft()
            if argtype is not None:
                try:
                    valu = (await self.model.type(argtype).norm(valu))[0]
                except Exception:
                    mesg = f'Invalid value for type ({argtype}): {valu}'
                    return self.help(mesg=mesg)

            if choices is not None and valu not in choices:
                marg = name if name.startswith('-') else f'<{name}>'
                cstr = ', '.join(str(c) for c in choices)
                mesg = f'Invalid choice for argument {marg} (choose from: {cstr}): {valu}'
                return self.help(mesg=mesg)

            vals.append(valu)

        opts[dest] = vals
        return True

    def help(self, mesg=None):

        posnames = [f'<{name}>' for (name, argdef) in self.posargs]

        posargs = ' '.join(posnames)

        def printItemDesc(item, desc=None, indent=2):
            base_w = 32
            wrap_w = 120 - base_w
            base = f'{"":<{indent}}{item}'
            if desc:
                wrap_desc = self._wrap_text(desc, wrap_w)
                self._printf(f'{base:<{base_w - 2}}: {wrap_desc[0]}')
                for ln in wrap_desc[1:]:
                    self._printf(f'{"":<{base_w}}{ln}')
            else:
                self._printf(f'{base}')

        if self.descr is not None:
            self._printf('')
            self._printf(self.descr)

        if (deprecated := self.cdef.get('deprecated')) is not None:
            dmsg = deprmesg(self.prog, deprecated)
            self._printf('')
            self._printf(f'Deprecated: {dmsg}')

        if (endpoints := self.cdef.get('endpoints')):
            self._printf('')
            self._printf('Endpoints:')

            groups = {}
            for endpoint in endpoints:
                base = endpoint.get('url') or endpoint_unconfigured_base
                groups.setdefault(base, []).append(endpoint)

            for base in sorted(groups, key=lambda b: (b != endpoint_unconfigured_base, b)):
                self._printf('')
                self._printf(f'  {base}')
                for endpoint in groups[base]:
                    printItemDesc(endpoint['path'], endpoint.get('desc'), indent=4)

        self._printf('')
        self._printf(f'Usage: {self.prog} [options] {posargs}')

        options = [x for x in self.allargs if x[0][0].startswith('-')]

        self._printf('')
        self._printf('Options:')
        self._printf('')

        for names, argdef in options:
            self._print_optarg(names, argdef)

        if self.posargs:

            self._printf('')
            self._printf('Arguments:')
            self._printf('')

            for name, argdef in self.posargs:
                self._print_posarg(name, argdef)

        if (cmdinputs := self.cdef.get('cmdinputs')) is not None:
            self._printf('')
            self._printf('Inputs:')
            self._printf('')

            rows = []
            for cmdinput in cmdinputs:
                if (form := cmdinput.get('form')) is not None:
                    rows.append((form, form, cmdinput.get('help', f'{form} nodes')))
                    continue

                iface = cmdinput.get('interface')
                desc = f'Nodes which implement the {iface} interface.'
                rows.append((iface, f'{iface} (interface)', cmdinput.get('help', desc)))

            for _, name, desc in sorted(rows):
                printItemDesc(name, desc)

        if mesg is not None:
            self.exc = s_exc.BadArg(mesg=mesg)

        self.exited = True
        return False

    def _wrap_text(self, text, width):
        lines, curline, curlen = [], [], 0
        for word in text.split():
            if curlen + len(word) + bool(curline) > width:
                lines.append(' '.join(curline))
                curline, curlen = [word], len(word)
            else:
                curline.append(word)
                curlen += len(word) + bool(curline)
        if curline:
            lines.append(' '.join(curline))
        return lines

    def _print_optarg(self, names, argdef):

        dest = self._get_dest_str(argdef)
        oact = argdef.get('action', 'store')

        if oact in ('store_true', 'store_false'):
            base = f'  {names[0]}'
        else:
            base = f'  {names[0]} {dest}'

        defval = argdef.get('default', s_common.novalu)
        choices = argdef.get('choices')
        helpstr = argdef.get('help', 'No help available.')

        if defval is not s_common.novalu and oact not in ('store_true', 'store_false'):
            if isinstance(defval, (tuple, list, dict)):
                defval_ls = pprint.pformat(defval, width=120).split('\n')
                defval = '\n'.join(ln.strip() for ln in defval_ls)

            if choices is None:
                if (lambda tst: '\n' in tst if isinstance(tst, str) else False)(defval):
                    helpstr = f'{helpstr} (default: \n{defval})'
                else:
                    helpstr = f'{helpstr} (default: {defval})'
            else:
                cstr = ', '.join(str(c) for c in choices)
                helpstr = f'{helpstr} (default: {defval}, choices: {cstr})'

        elif choices is not None:
            cstr = ', '.join(str(c) for c in choices)
            helpstr = f'{helpstr} (choices: {cstr})'

        helplst = helpstr.split('\n')
        if helplst and not helplst[0].strip():
            helplst = helplst[1:]
        min_space = min((len(ln) - len(ln.lstrip()) for ln in helplst if ln.strip()), default=0)

        base_w = 32
        wrap_w = 120 - base_w

        first = helplst[0][min_space:]
        wrap_first = self._wrap_text(first, wrap_w)
        self._printf(f'{base:<{base_w - 2}}: {wrap_first[0]}')

        if (deprecated := argdef.get('deprecated')) is not None:
            mesg = deprmesg(names[0], deprecated)
            self._printf(f'{"":<{base_w - 2}}  Deprecated: {mesg}')

        for ln in wrap_first[1:]: self._printf(f'{"":<{base_w}}{ln}')
        for ln in helplst[1:]:
            lead_s = len(ln) - len(ln.lstrip())
            rel_ind = lead_s - min_space
            ind = ' ' * (base_w + rel_ind)
            wrapped = self._wrap_text(ln.lstrip(), wrap_w - rel_ind)
            for wl in wrapped:
                self._printf(f'{ind}{wl}')

    def _print_posarg(self, name, argdef):
        dest = self._get_dest_str(argdef)
        helpstr = argdef.get('help', 'No help available')

        choices = argdef.get('choices')
        if choices is not None:
            cstr = ', '.join(str(c) for c in choices)
            helpstr = f'{helpstr} (choices: {cstr})'

        base = f'  {dest}'.ljust(30)
        self._printf(f'{base}: {helpstr}')

    def _get_dest_str(self, argdef):

        dest = argdef.get('dest')
        nargs = argdef.get('nargs')

        if nargs == '*':
            return f'[<{dest}> ...]'

        if nargs == '+':
            return f'<{dest}> [<{dest}> ...]'

        if nargs == '?':
            return f'[{dest}]'

        return f'<{dest}>'

class Cmd:
    '''
    A one line description of the command.

    Command usage details and long form description.

    Example:

        cmd --help

    '''
    name = 'cmd'
    pkgname = ''
    readonly = False
    # The edition providing this command, or None when every Cortex has it.
    _cortex_edition = None

    def __init__(self, runt, runtsafe):

        self.opts = None
        self.argv = None

        self.runt = runt
        self.runtsafe = runtsafe

        self.pars = self.getArgParser()
        self.pars.printf = runt.printf

    def isReadOnly(self):
        return self.readonly

    @classmethod
    def getCmdBrief(cls):
        return cls.__doc__.strip().split('\n')[0]

    def getName(self):
        return self.name

    def getDescr(self):
        return self.__class__.__doc__

    def getArgParser(self, cdef=None):
        return Parser(prog=self.getName(), descr=self.getDescr(), model=self.runt.model, cdef=cdef)

    async def setArgv(self, argv):

        self.argv = argv

        try:
            self.opts = await self.pars.parse_args(self.argv)
        except s_exc.BadSyntax:  # pragma: no cover
            pass

        for item, depr in self.pars.deprs.items():
            mesg = deprmesg(item, depr)
            await self.runt.warnonce(mesg)

        for line in self.pars.mesgs:
            await self.runt.printf(line)

        if self.pars.exc is not None:
            raise self.pars.exc

        return not self.pars.exited

    async def execStormCmd(self, runt, genr):  # pragma: no cover
        ''' Abstract base method '''
        raise s_exc.NoSuchImpl(mesg='Subclass must implement execStormCmd')
        for item in genr:
            yield item

    @classmethod
    def getRuntPode(cls, model):
        props = {
            'doc': cls.getCmdBrief()
        }

        if cls.pkgname:
            props['package'] = cls.pkgname

        if cls._cortex_edition is not None:
            props['edition'] = cls._cortex_edition

        props = model.form('syn:cmd').wrapRuntProps(props)

        return (('syn:cmd', cls.name), {'props': props})

class PureCmd(Cmd):

    # pure commands are all "readonly" safe because their perms are enforced
    # by the underlying runtime executing storm operations that are readonly
    # or not
    readonly = True

    def __init__(self, cdef, runt, runtsafe, pkgdef=None):
        self.cdef = cdef
        self.pkgdef = pkgdef
        Cmd.__init__(self, runt, runtsafe)

    def getDescr(self):
        return self.cdef.get('desc', 'no documentation provided')

    def getName(self):
        return self.cdef.get('name')

    def getArgParser(self):

        pars = Cmd.getArgParser(self, cdef=self.cdef)
        for name, opts in self.cdef.get('cmdargs', ()):
            pars.add_argument(name, **opts)

        return pars

    async def execStormCmd(self, runt, genr):

        name = self.getName()

        # if a command requires perms, check em!
        # ( used to create more intuitive perm boundaries )
        perms = self.cdef.get('perms')
        if perms is not None:
            allowed = False
            for perm in perms:
                if runt.allowed(perm):
                    allowed = True
                    break

            if not allowed:
                permtext = ' or '.join(('.'.join(p) for p in perms))
                mesg = f'Command ({name}) requires permission: {permtext}'
                raise s_exc.AuthDeny(mesg=mesg, user=runt.user.iden, username=runt.user.name)

        query = await runt.view.core.getStormQueryForDef(self.cdef, pkgdef=self.pkgdef)

        cmdopts = s_stormtypes.CmdOpts(self)

        # copy the author declared cmdconf so the package definition is never
        # modified by running one of its commands.
        cmdconf = {}
        if (authconf := self.cdef.get('cmdconf')) is not None:
            cmdconf = s_msgpack.deepcopy(authconf, use_list=True)

        opts = {
            'vars': {
                'cmdopts': cmdopts,
                'cmdconf': cmdconf,
            }
        }

        if (deprecated := self.cdef.get('deprecated')) is not None:
            mesg = deprmesg(name, deprecated)
            await self.runt.warnonce(mesg)

        if self.runtsafe:
            data = {'pathvars': {}}
            async def genx():
                async for xnode, xpath in genr:
                    data['pathvars'] = xpath.vars.copy()
                    xpath.initframe(initvars={'cmdopts': cmdopts})
                    yield xnode, xpath

            async with runt.getCmdRuntime(query, opts=opts) as subr:
                async for node, path in subr.execute(genr=genx()):
                    path.finiframe()
                    path.vars.update(data['pathvars'])
                    yield node, path
        else:
            async with runt.getCmdRuntime(query, opts=opts) as subr:
                async for node, path in genr:
                    pathvars = path.vars.copy()
                    async def genx():
                        path.initframe(initvars={'cmdopts': cmdopts})
                        yield node, path

                    async for xnode, xpath in subr.execute(genr=genx()):
                        xpath.finiframe()
                        xpath.vars.update(pathvars)
                        yield xnode, xpath

class DivertCmd(Cmd):
    '''
    Either consume a generator or yield it's results based on a conditional.

    NOTE: This command is purpose built to facilitate the --yield convention
          common to storm commands.

    NOTE: The genr argument must not be a function that returns, else it will
          be invoked for each inbound node.

    Example:
        divert $cmdopts.yield $fooBarBaz()
    '''
    name = 'divert'
    readonly = True

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('cond', help='The conditional value for the yield option.')
        pars.add_argument('genr', help='The generator function value that yields nodes.')
        pars.add_argument('--size', default=None, help='The max number of times to iterate the generator.')
        return pars

    async def execStormCmd(self, runt, genr):

        async def run(item):
            if not isinstance(self.opts.genr, types.AsyncGeneratorType):
                raise s_exc.BadArg(mesg='The genr argument must yield nodes')

            size = await s_stormtypes.toint(self.opts.size, noneok=True)
            doyield = await s_stormtypes.tobool(self.opts.cond)

            try:
                count = 0
                if doyield:

                    async for genritem in self.opts.genr:
                        yield genritem
                        count += 1
                        if size is not None and count >= size:
                            break
                else:

                    async for genritem in self.opts.genr:
                        await asyncio.sleep(0)
                        count += 1
                        if size is not None and count >= size:
                            break

                    if item is not None:
                        yield item

            finally:
                await self.opts.genr.aclose()

        empty = True
        async for item in genr:
            empty = False
            async for runitem in run(item):
                yield runitem

        if empty:
            async for runitem in run(None):
                yield runitem

class BatchCmd(Cmd):
    '''
    Run a query with batched sets of nodes.

    The batched query will have the set of inbound nodes available in the
    variable $nodes.

    This command also takes a conditional as an argument. If the conditional
    evaluates to true, the nodes returned by the batched query will be yielded,
    if it evaluates to false, the inbound nodes will be yielded after executing the
    batched query.

    NOTE: This command is intended to facilitate use cases such as queries to external
          APIs with aggregate node values to reduce quota consumption. As this command
          interrupts the node stream, it should be used carefully to avoid unintended
          slowdowns in the pipeline.

    Example:

        // Execute a query with batches of 5 nodes, then yield the inbound nodes
        batch (false) --size 5 { $lib.print($nodes) }
    '''
    name = 'batch'

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('cond', help='The conditional value for the yield option.')
        pars.add_argument('query', help='The query to execute with batched nodes.')
        pars.add_argument('--size', default=10,
                          help='The number of nodes to collect before running the batched query (max 10000).')
        return pars

    async def execStormCmd(self, runt, genr):

        if not self.runtsafe:
            mesg = 'batch arguments must be runtsafe.'
            raise s_exc.StormRuntimeError(mesg=mesg)

        size = await s_stormtypes.toint(self.opts.size)
        if size > 10000:
            mesg = f'Specified batch size ({size}) is above the maximum (10000).'
            raise s_exc.BadArg(mesg=mesg)

        _query = await s_stormtypes.tostr(self.opts.query)
        query = await runt.getStormQuery(_query)
        doyield = await s_stormtypes.tobool(self.opts.cond)

        async with runt.getSubRuntime(query, opts={'vars': {'nodes': []}}) as subr:

            nodeset = []
            pathset = []

            async for node, path in genr:

                nodeset.append(node)
                pathset.append(path)

                if len(nodeset) >= size:
                    await subr.setVar('nodes', nodeset)
                    subp = None
                    async for subp in subr.execute():
                        await asyncio.sleep(0)
                        if doyield:
                            yield subp

                    if not doyield:
                        for item in zip(nodeset, pathset):
                            await asyncio.sleep(0)
                            if subp is not None:
                                item[1].vars.update(subp[1].vars)
                            yield item

                    nodeset.clear()
                    pathset.clear()

            if len(nodeset) > 0:
                await subr.setVar('nodes', nodeset)
                subp = None
                async for subp in subr.execute():
                    await asyncio.sleep(0)
                    if doyield:
                        yield subp

                if not doyield:
                    for item in zip(nodeset, pathset):
                        await asyncio.sleep(0)
                        if subp is not None:
                            item[1].vars.update(subp[1].vars)
                        yield item

class HelpCmd(Cmd):
    '''
    List available information about Storm and brief descriptions of different items.

    Notes:

        If an item is provided, this can be a string or a function.

    Examples:

        // Get all available commands, libraries, types, and their brief descriptions.
        help

        // Only get commands which have "model" in the name.
        help model

        // Get help about the base Storm library
        help $lib

        // Get detailed help about a specific library or library function
        help --verbose $lib.print

        // Get detailed help about a named Storm type
        help --verbose str

        // Get help about a method from a $node object
        <inbound $node> help $node.tags

    '''
    name = 'help'

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('-v', '--verbose', default=False, action='store_true',
                          help='Display detailed help when available.')
        pars.add_argument('item', nargs='?',
                          help='List information about a subset of commands or a specific item.')
        return pars

    async def execStormCmd(self, runt, genr):

        node = None
        async for node, path in genr:
            await self._runHelp(runt)
            yield node, path

        if node is None and self.runtsafe:
            await self._runHelp(runt)

    async def _runHelp(self, runt: Runtime):

        item = self.opts.item

        if item is not None and \
                not isinstance(item, (str, s_node.Node, s_node.Path, s_stormtypes.StormType)) and \
                not callable(item):
            mesg = f'Item must be a Storm type name, a Storm library, or a Storm command name to search for. Got' \
                   f' {await s_stormtypes.totype(item, basetypes=True)}'
            raise s_exc.BadArg(mesg=mesg)

        if isinstance(item, s_stormtypes.Lib):
            await self._handleLibHelp(item, runt, verbose=self.opts.verbose)
            return

        if isinstance(item, s_stormtypes.StormType):
            if item._storm_typename in s_stormtypes.registry.known_types:
                await self._handleTypeHelp(item._storm_typename, runt, verbose=self.opts.verbose)
                return
            raise s_exc.BadArg(mesg=f'Unknown storm type encountered: {await s_stormtypes.totype(item, basetypes=True)}')

        if isinstance(item, s_node.Node):
            await self._handleTypeHelp('node', runt, verbose=self.opts.verbose)
            return

        if isinstance(item, s_node.Path):
            await self._handleTypeHelp('node:path', runt, verbose=self.opts.verbose)
            return

        # Handle $lib.inet.http.get / $str.split / $lib.gen.orgByName
        if callable(item):

            if hasattr(item, '__func__'):
                # https://docs.python.org/3/reference/datamodel.html#instance-methods
                await self._handleBoundMethod(item, runt, verbose=self.opts.verbose)
                return

            if hasattr(item, '_storm_runtime_lib_func'):
                await self._handleStormLibMethod(item, runt, verbose=self.opts.verbose)
                return

            styp = await s_stormtypes.totype(item, basetypes=True)
            if styp in ('telepath:proxy:method', 'telepath:proxy:genrmethod'):
                raise s_exc.BadArg(mesg='help does not support Telepath proxy methods.')

            raise s_exc.BadArg(mesg='help does not currently support runtime defined functions.')

        foundtype = False
        if item in s_stormtypes.registry.known_types:
            foundtype = True
            await self._handleTypeHelp(item, runt, verbose=self.opts.verbose)

        return await self._handleGenericCommandHelp(item, runt, foundtype=foundtype)

    async def _handleGenericCommandHelp(self, item, runt, foundtype=False):

        stormcmds = sorted(runt.view.core.getStormCmds())

        if item:
            stormcmds = [c for c in stormcmds if item in c[0]]
            if not stormcmds:
                if not foundtype:
                    await runt.printf(f'No commands found matching "{item}"')
                    return

        stormpkgs = await runt.view.core.getStormPkgs()

        pkgsvcs = {}
        pkgcmds = {}
        pkgmap = {}

        for pkg in stormpkgs:
            pkgname = pkg.get('name')

            for cmd in pkg.get('commands', []):
                pkgmap[cmd.get('name')] = pkgname

            svcname = runt.view.core.getStormPkgSvc(pkgname)
            if svcname is not None:
                pkgsvcs[pkgname] = svcname

        if stormcmds:

            if foundtype:
                await runt.printf('')
                await runt.printf('*' * 80)
                await runt.printf('')

            await runt.printf('The following Storm commands are available:')

            maxlen = max(len(x[0]) for x in stormcmds)

            for name, ctor in stormcmds:
                cmdinfo = f'{name:<{maxlen}}: {ctor.getCmdBrief()}'
                pkgcmds.setdefault(pkgmap.get(name, 'synapse'), []).append(cmdinfo)

            syncmds = pkgcmds.pop('synapse', [])
            if syncmds:

                await runt.printf('package: synapse')

                for cmd in syncmds:
                    await runt.printf(cmd)

                await runt.printf('')

            for name, cmds in sorted(pkgcmds.items()):
                svcinfo = pkgsvcs.get(name)

                if svcinfo:
                    await runt.printf(f'service: {svcinfo}')

                await runt.printf(f'package: {name}')

                for cmd in cmds:
                    await runt.printf(cmd)

                await runt.printf('')

            await runt.printf('For detailed help on any command, use <cmd> --help')

    async def _handleLibHelp(self, lib: s_stormtypes.Lib, runt: Runtime, verbose: bool =False):

        try:
            preamble = self._getChildLibs(lib)
        except s_exc.NoSuchName as e:
            raise s_exc.BadArg(mesg='Help does not currently support imported Storm modules.') from None

        page = s_autodoc.MdHelp()

        if hasattr(lib, '_storm_lib_path'):
            libsinfo = s_stormtypes.registry.getLibDocs(lib)

            s_autodoc.docStormTypesMd(page, libsinfo,
                                      islib=True,
                                      lvl=0,
                                      oneline=not verbose,
                                      preamble=preamble,
                                      group=True,
                                      )
        else:
            page.addLines(*preamble)

        for line in page.lines:
            await runt.printf(line)

    def _getChildLibs(self, lib: s_stormtypes.Lib):
        corelibs = self.runt.view.core.getStormLib(lib.name)
        if corelibs is None:
            raise s_exc.NoSuchName(mesg=f'Cannot find lib name [{lib.name}]')

        data = []
        lines = []

        libbase = ('lib',) + lib.name
        q = collections.deque()
        for child, lnfo in corelibs[1].items():
            q.append(((child,), lnfo))
        while q:
            child, lnfo = q.popleft()
            path = libbase + child
            _, subs, cnfo = lnfo
            ctor = cnfo.get('ctor')
            if ctor and not ctor._storm_lib_private:
                data.append((path, ctor))
            for sub, lnfo in subs.items():
                _sub = child + (sub,)
                q.append((_sub, lnfo))
        if not data:
            return lines

        data = sorted(data, key=lambda x: x[0])

        lines.append('The following libraries are available:')
        lines.append('')
        for path, ctor in data:
            name = f'${".".join(path)}'
            desc = ctor.__doc__.strip().split('\n')[0]
            lines.append(f'{name.ljust(30)}: {desc}')
        lines.append('')

        return lines

    async def _handleTypeHelp(self, styp: str, runt: Runtime, verbose: bool =False):
        typeinfo = s_stormtypes.registry.getTypeDocs(styp)
        page = s_autodoc.MdHelp()

        s_autodoc.docStormTypesMd(page, typeinfo,
                                  islib=False,
                                  lvl=0,
                                  oneline=not verbose,
                                  group=True,
                                  )
        for line in page.lines:
            await runt.printf(line)

    async def _handleBoundMethod(self, func, runt: Runtime, verbose: bool =False):
        # Bound methods must be bound to a Lib or Prim object.
        # Determine what they are, get those docs exactly, and then render them.

        cls = func.__self__
        fname = func.__name__

        if isinstance(cls, s_stormtypes.Lib):
            libsinfo = s_stormtypes.registry.getLibDocs(cls)
            for lifo in libsinfo:
                nlocs = []
                for locl in lifo['locals']:
                    ltyp = locl.get('type')
                    if not isinstance(ltyp, dict):
                        continue
                    if ltyp.get('_funcname', '') == fname:
                        nlocs.append(locl)
                lifo['locals'] = nlocs
                if len(lifo['locals']) == 0:
                    await runt.warn(f'Unable to find doc for {func}')

            page = s_autodoc.MdHelp()

            s_autodoc.docStormTypesMd(page, libsinfo,
                                      islib=True,
                                      lvl=0,
                                      addheader=False,
                                      oneline=not verbose,
                                      group=True,
                                      )
            for line in page.lines:
                await runt.printf(line)

        elif isinstance(cls, s_stormtypes.Prim):
            typeinfo = s_stormtypes.registry.getTypeDocs(cls._storm_typename)
            for lifo in typeinfo:
                lifo['locals'] = [loc for loc in lifo['locals'] if loc.get('type', {}).get('_funcname', '') == fname]
                if len(lifo['locals']) == 0:
                    await runt.warn(f'Unable to find doc for {func}')

            page = s_autodoc.MdHelp()

            s_autodoc.docStormTypesMd(page, typeinfo,
                                      islib=False,
                                      lvl=0,
                                      oneline=not verbose,
                                      group=True,
                                      )
            for line in page.lines:
                await runt.printf(line)

        else:  # pragma: no cover
            raise s_exc.StormRuntimeError(mesg=f'Unknown bound method {func}')

    async def _handleStormLibMethod(self, func, runt: Runtime, verbose: bool =False):
        # Storm library methods must be derived from a library definition.
        # Determine the parent lib and get those docs exactly, and then render them.

        cls = getattr(func, '_storm_runtime_lib', None)
        fname = getattr(func, '_storm_runtime_lib_func', None)

        if isinstance(cls, s_stormtypes.Lib):
            libsinfo = s_stormtypes.registry.getLibDocs(cls)
            for lifo in libsinfo:
                nlocs = []
                for locl in lifo['locals']:
                    if locl.get('name') == fname:
                        nlocs.append(locl)
                lifo['locals'] = nlocs
                if len(lifo['locals']) == 0:
                    await runt.warn(f'Unable to find doc for {func}')

            page = s_autodoc.MdHelp()

            s_autodoc.docStormTypesMd(page, libsinfo,
                                      islib=True,
                                      lvl=0,
                                      addheader=False,
                                      oneline=not verbose,
                                      group=True,
                                      )
            for line in page.lines:
                await runt.printf(line)

        else:  # pragma: no cover
            raise s_exc.StormRuntimeError(mesg=f'Unknown runtime lib method {func} {cls} {fname}')

class DiffCmd(Cmd):
    '''
    Generate a list of nodes with changes in the top layer of the current view.

    Examples:

        // Lift all nodes with any changes
        diff

        // Lift ou:org nodes that were added in the top layer.
        diff --prop ou:org

        // Lift inet:ip nodes with the :asn property modified in the top layer.
        diff --prop inet:ip:asn

        // Lift the nodes with the tag #cno.mal.redtree added in the top layer.
        diff --tag cno.mal.redtree

        // Lift nodes by multiple tags (results are uniqued)
        diff --tag cno.mal.redtree rep.vt

        // Lift nodes by tags specified in a list variable
        $tags=(cno.mal.redtree, rep.vt) diff --tag $tags
    '''
    name = 'diff'
    readonly = True

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('--tag', default=None, nargs='*',
                          help='Lift only nodes with the given tag (or tags) in the top layer.')
        pars.add_argument('--prop', default=None, help='Lift nodes with changes to the given property the top layer.')
        return pars

    async def execStormCmd(self, runt, genr):

        if runt.view.parent is None:
            mesg = 'You may only generate a diff in a forked view.'
            raise s_exc.StormRuntimeError(mesg=mesg)

        async for item in genr:
            yield item

        if self.opts.tag and self.opts.prop:
            mesg = 'You may specify --tag *or* --prop but not both.'
            raise s_exc.BadArg(mesg=mesg)

        if self.opts.tag:

            tags = []
            for tag in self.opts.tag:
                tag = await s_stormtypes.toprim(tag)
                if isinstance(tag, (list, tuple)):
                    tags.extend(tag)
                else:
                    tags.append(tag)

            for tag in tags:
                if not isinstance(tag, str):
                    name = await s_stormtypes.totype(tag, basetypes=True)
                    mesg = f'diff --tag arguments must be strings, got {name}.'
                    raise s_exc.BadArg(mesg=mesg)

            layr = runt.view.wlyr
            async for nid, sode in layr.liftByTags(tags):
                node = await self.runt.view._joinStorNode(nid)
                if node is not None:
                    yield node, runt.initPath(node)

            # a tag removed in this view is stored as a tombstone, which the lift above
            # does not see, so walk them too. this mirrors the --prop branch below.
            for tag in tags:
                async for nid in layr.iterTagTombstones(tag):
                    node = await self.runt.view._joinStorNode(nid)
                    if node is not None:
                        yield node, runt.initPath(node)

            return

        if self.opts.prop:

            layr = runt.view.wlyr
            propname = await s_stormtypes.tostr(self.opts.prop)

            if (prop := self.runt.view.core.model.prop(propname)) is None:
                mesg = f'The property {propname} does not exist.'
                raise s_exc.NoSuchProp(mesg=mesg)

            if prop.isform:
                liftform = prop.name
                liftprop = None
            else:
                liftform = prop.form.name
                liftprop = prop.name

            async for _, nid, sode in layr.liftByProp(liftform, liftprop):
                if (node := await self.runt.view._joinStorNode(nid)) is not None:
                    yield node, runt.initPath(node)

            async for nid in layr.iterPropTombstones(liftform, liftprop):
                if (node := await self.runt.view._joinStorNode(nid)) is not None:
                    yield node, runt.initPath(node)

            return

        async for nid, sode in runt.view.wlyr.getStorNodes():
            if sode.get('antivalu') is not None:
                node = await runt.view.getDeletedRuntNode(nid)
            else:
                node = await runt.view.getNodeByNid(nid)

            if node is not None:
                yield node, runt.initPath(node)

class CopyToCmd(Cmd):
    '''
    Copy nodes from the current view into another view.

    Examples:

        // Copy all nodes tagged with #cno.mal.redtree to the target view.
        #cno.mal.redtree | copyto 33c971ac77943da91392dadd0eec0571
    '''
    name = 'copyto'

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('--no-data', default=False, action='store_true',
                          help='Do not copy node data to the destination view.')
        pars.add_argument('view', help='The destination view ID to copy the nodes to.')
        return pars

    async def execStormCmd(self, runt, genr):

        if not self.runtsafe:
            mesg = 'copyto arguments must be runtsafe.'
            raise s_exc.StormRuntimeError(mesg=mesg)

        iden = await s_stormtypes.tostr(self.opts.view)

        view = runt.view.core.getView(iden)
        if view is None:
            raise s_exc.NoSuchView(mesg=f'No such view: {iden=}', iden=iden)

        runt.confirm(('view', 'read'), gateiden=view.iden)

        layriden = view.wlyr.iden

        async for node, path in genr:

            runt.confirm(node.form.addperm, gateiden=layriden)
            for name in node.getPropNames():
                runt.confirmPropSet(node.form.props[name], layriden=layriden)

            for tag in node.getTagNames():
                runt.confirm(('node', 'tag', 'add', *tag.split('.')), gateiden=layriden)

            if not self.opts.no_data:
                async for name in node.iterDataKeys():
                    runt.confirm(('node', 'data', 'set', name), gateiden=layriden)

            async with view.getEditor() as editor:

                nval, norminfo = await node.form.type.normFromTypedValu(node.ndef[1], opts=view.normopts)
                proto = await editor.addNode(node.ndef[0], nval, norminfo=norminfo)

                await proto.setMeta('created', node.getMeta('created'))

                for name, valu in node.getStormProps().items():

                    prop = node.form.prop(name)
                    if prop.info.get('computed'):
                        # re-derived by destination ctor; never copy directly
                        continue

                    # tostor() as the storm edit path does: tostorm() hands back runtime
                    # values, so an array arrives as a List of typed members
                    await proto.set(name, await s_stormtypes.tostor(valu))

                for name, valu in node.getTags():
                    await proto.addTag(name, valu=valu)

                for tagname, tagprops in node.getStormTagProps().items():
                    for propname, valu in tagprops.items():
                        await proto.setTagProp(tagname, propname, await s_stormtypes.tostor(valu))

                if not self.opts.no_data:
                    async for name, valu in node.iterData():
                        await proto.setData(name, valu)

                verbs = {}
                async for verb, n2nid in node.iterEdgesN1():

                    if not verbs.get(verb):
                        runt.confirm(('node', 'edge', 'add', verb), gateiden=layriden)
                        verbs[verb] = True

                    await proto.addEdge(verb, n2nid)

                # for the reverse edges, we'll need to make edits to the n1 node
                async for verb, n1nid in node.iterEdgesN2():

                    if not verbs.get(verb):
                        runt.confirm(('node', 'edge', 'add', verb), gateiden=layriden)
                        verbs[verb] = True

                    n1proto = await editor.getNodeByNid(n1nid)
                    if n1proto is not None:
                        await n1proto.addEdge(verb, node.nid, n2form=node.form.name)

            yield node, path

class MergeCmd(Cmd):
    '''
    Merge edits from the incoming nodes down to the next layer.

    NOTE: This command requires the current view to be a fork.

    NOTE: The arguments for including/excluding tags can accept tag glob
          expressions for specifying tags. For more information on tag glob
          expressions, check the Synapse documentation for $node.globtags().

    NOTE: If --wipe is specified, and there are nodes that cannot be merged,
          they will be skipped (with a warning printed) and removed when
          the top layer is replaced. This should occur infrequently, for example,
          when a form is locked due to deprecation, a form no longer exists,
          or the data at rest fails normalization.

    Examples:

        // Having tagged a new #cno.mal.redtree subgraph in a forked view...
        #cno.mal.redtree | merge --apply

        // Print out what the merge command *would* do but dont.
        #cno.mal.redtree | merge

        // Merge any org nodes with changes in the top layer.
        diff | +ou:org | merge --apply

        // Merge all tags other than cno.* from ou:org nodes with edits in the
        // top layer.
        diff | +ou:org | merge --only-tags --exclude-tags cno.** --apply

        // Merge only tags rep.vt.* and rep.whoxy.* from ou:org nodes with edits
        // in the top layer.
        diff | +ou:org | merge --include-tags rep.vt.* rep.whoxy.* --apply

        // Lift only inet:ip nodes with a changed :asn property in top layer
        // and merge all changes.
        diff --prop inet:ip:asn | merge --apply

        // Lift only nodes with an added #cno.mal.redtree tag in the top layer and merge them.
        diff --tag cno.mal.redtree | merge --apply
    '''
    name = 'merge'

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('--apply', default=False, action='store_true',
                          help='Execute the merge changes.')
        pars.add_argument('--wipe', default=False, action='store_true',
                          help='Replace the top layer in the view with a fresh layer.')
        pars.add_argument('--no-tags', default=False, action='store_true',
                          help='Do not merge tags/tagprops or syn:tag nodes.')
        pars.add_argument('--only-tags', default=False, action='store_true',
                          help='Only merge tags/tagprops or syn:tag nodes.')
        pars.add_argument('--include-tags', default=[], nargs='*',
                          help='Include specific tags/tagprops or syn:tag nodes when '
                               'merging, others are ignored. Tag glob expressions may '
                               'be used to specify the tags.')
        pars.add_argument('--exclude-tags', default=[], nargs='*',
                          help='Exclude specific tags/tagprops or syn:tag nodes from merge.'
                               'Tag glob expressions may be used to specify the tags.')
        pars.add_argument('--include-props', default=[], nargs='*',
                          help='Include specific props when merging, others are ignored.')
        pars.add_argument('--exclude-props', default=[], nargs='*',
                          help='Exclude specific props from merge.')
        pars.add_argument('--diff', default=False, action='store_true',
                          help='Enumerate all changes in the current layer.')
        return pars

    def _getTagFilter(self):
        if self.opts.include_tags:
            globs = s_cache.TagGlobs()
            for name in self.opts.include_tags:
                globs.add(name, True)

            def tagfilter(tag):
                if globs.get(tag):
                    return False
                return True

            return tagfilter

        if self.opts.exclude_tags:
            globs = s_cache.TagGlobs()
            for name in self.opts.exclude_tags:
                globs.add(name, True)

            def tagfilter(tag):
                if globs.get(tag):
                    return True
                return False

            return tagfilter

        return None

    def _getPropFilter(self):
        if self.opts.include_props:

            _include_props = set(self.opts.include_props)

            def propfilter(prop):
                return prop not in _include_props

            return propfilter

        if self.opts.exclude_props:

            _exclude_props = set(self.opts.exclude_props)

            def propfilter(prop):
                return prop in _exclude_props

            return propfilter

        return None

    async def _checkNodePerms(self, node, sode, runt, allows):

        core = runt.view.core
        layr0 = runt.view.wlyr.iden
        layr1 = runt.view.layers[1].iden

        if not allows['formtombs'] and sode.get('antivalu') is not None:
            runt.confirm(('node', 'del', node.form.name), gateiden=layr1)
            return

        if not allows['forms'] and sode.get('valu') is not None:
            if not self.opts.wipe:
                runt.confirm(('node', 'del', node.form.name), gateiden=layr0)
            runt.confirm(('node', 'add', node.form.name), gateiden=layr1)

        if not allows['props']:
            for name in sode.get('props', {}).keys():
                prop = node.form.prop(name)
                if not self.opts.wipe:
                    runt.confirmPropDel(prop, layriden=layr0)
                runt.confirmPropSet(prop, layriden=layr1)

        if not allows['proptombs']:
            for name in sode.get('antiprops', {}).keys():
                prop = node.form.prop(name)
                runt.confirmPropDel(prop, layriden=layr1)

        if not allows['tags']:

            tags = []
            tagadds = []
            for tag, valu in sode.get('tags', {}).items():
                if valu != (None, None, None):
                    tagadds.append(tag)
                    tagperm = tuple(tag.split('.'))
                    if not self.opts.wipe:
                        runt.confirm(('node', 'tag', 'del') + tagperm, gateiden=layr0)
                    runt.confirm(('node', 'tag', 'add') + tagperm, gateiden=layr1)
                else:
                    tags.append((len(tag), tag))

            for _, tag in sorted(tags, reverse=True):
                look = tag + '.'
                if any([tagadd.startswith(look) for tagadd in tagadds]):
                    continue

                tagadds.append(tag)
                tagperm = tuple(tag.split('.'))
                if not self.opts.wipe:
                    runt.confirm(('node', 'tag', 'del') + tagperm, gateiden=layr0)
                runt.confirm(('node', 'tag', 'add') + tagperm, gateiden=layr1)

            for tag in sode.get('tagprops', {}).keys():
                tagperm = tuple(tag.split('.'))
                if not self.opts.wipe:
                    runt.confirm(('node', 'tag', 'del') + tagperm, gateiden=layr0)
                runt.confirm(('node', 'tag', 'add') + tagperm, gateiden=layr1)

        if not allows['tagtombs']:
            for tag in sode.get('antitags', {}).keys():
                tagperm = tuple(tag.split('.'))
                runt.confirm(('node', 'tag', 'del') + tagperm, gateiden=layr1)

            for tag in sode.get('antitagprops', {}).keys():
                tagperm = tuple(tag.split('.'))
                runt.confirm(('node', 'tag', 'del') + tagperm, gateiden=layr1)

        if not (allows['ndata'] and allows['ndatatombs']):
            async for abrv, tomb in runt.view.wlyr.iterNodeDataKeys(node.nid):
                name = core.getAbrvIndx(abrv)[0]
                if tomb:
                    runt.confirm(('node', 'data', 'del', name), gateiden=layr1)
                else:
                    if not self.opts.wipe:
                        runt.confirm(('node', 'data', 'del', name), gateiden=layr0)
                    runt.confirm(('node', 'data', 'set', name), gateiden=layr1)

        if not (allows['edges'] and allows['edgetombs']):
            async for vabrv, tomb in runt.view.wlyr.iterNodeEdgeVerbsN1(node.nid):
                verb = core.getAbrvIndx(vabrv)[0]
                if tomb:
                    runt.confirm(('node', 'edge', 'del', verb), gateiden=layr1)
                else:
                    if not self.opts.wipe:
                        runt.confirm(('node', 'edge', 'del', verb), gateiden=layr0)
                    runt.confirm(('node', 'edge', 'add', verb), gateiden=layr1)

    async def execStormCmd(self, runt, genr):

        if runt.view.parent is None:
            mesg = 'You may only merge nodes in forked views'
            raise s_exc.CantMergeView(mesg=mesg)

        if self.opts.wipe:
            mesg = 'merge --wipe requires view admin'
            runt.reqAdmin(gateiden=runt.view.iden, mesg=mesg)
            runt.confirm(('layer', 'del'), gateiden=runt.view.layers[0].iden)

        doapply = self.doapply = self.opts.apply
        self.notags = self.opts.no_tags
        self.onlytags = self.opts.only_tags

        self.tagfilter = self._getTagFilter()
        self.propfilter = self._getPropFilter()

        layr0 = runt.view.wlyr
        layr1 = runt.view.layers[1]

        allows = None
        doperms = doapply and not (runt.isAdmin(gateiden=layr0.iden) and runt.isAdmin(gateiden=layr1.iden))

        if doperms:
            if not self.opts.wipe:
                allows = {
                    'forms': runt.user.allowed(('node', 'del'), gateiden=layr0.iden, deepdeny=True) and
                             runt.user.allowed(('node', 'add'), gateiden=layr1.iden, deepdeny=True),
                    'props': runt.user.allowed(('node', 'prop', 'del'), gateiden=layr0.iden, deepdeny=True) and
                             runt.user.allowed(('node', 'prop', 'set'), gateiden=layr1.iden, deepdeny=True),
                    'tags': runt.user.allowed(('node', 'tag', 'del'), gateiden=layr0.iden, deepdeny=True) and
                            runt.user.allowed(('node', 'tag', 'add'), gateiden=layr1.iden, deepdeny=True),
                    'ndata': runt.user.allowed(('node', 'data', 'del'), gateiden=layr0.iden, deepdeny=True) and
                             runt.user.allowed(('node', 'data', 'set'), gateiden=layr1.iden, deepdeny=True),
                    'edges': runt.user.allowed(('node', 'edge', 'del'), gateiden=layr0.iden, deepdeny=True) and
                             runt.user.allowed(('node', 'edge', 'add'), gateiden=layr1.iden, deepdeny=True),
                    'formtombs': runt.user.allowed(('node', 'del'), gateiden=layr1.iden, deepdeny=True),
                    'proptombs': runt.user.allowed(('node', 'prop', 'del'), gateiden=layr1.iden, deepdeny=True),
                    'tagtombs': runt.user.allowed(('node', 'tag', 'del'), gateiden=layr1.iden, deepdeny=True),
                    'ndatatombs': runt.user.allowed(('node', 'data', 'del'), gateiden=layr1.iden, deepdeny=True),
                    'edgetombs': runt.user.allowed(('node', 'edge', 'del'), gateiden=layr1.iden, deepdeny=True),
                }
            else:
                allows = {
                    'forms': runt.user.allowed(('node', 'add'), gateiden=layr1.iden, deepdeny=True),
                    'props': runt.user.allowed(('node', 'prop', 'set'), gateiden=layr1.iden, deepdeny=True),
                    'tags': runt.user.allowed(('node', 'tag', 'add'), gateiden=layr1.iden, deepdeny=True),
                    'ndata': runt.user.allowed(('node', 'data', 'set'), gateiden=layr1.iden, deepdeny=True),
                    'edges': runt.user.allowed(('node', 'edge', 'add'), gateiden=layr1.iden, deepdeny=True),
                    'formtombs': runt.user.allowed(('node', 'del'), gateiden=layr1.iden, deepdeny=True),
                    'proptombs': runt.user.allowed(('node', 'prop', 'del'), gateiden=layr1.iden, deepdeny=True),
                    'tagtombs': runt.user.allowed(('node', 'tag', 'del'), gateiden=layr1.iden, deepdeny=True),
                    'ndatatombs': runt.user.allowed(('node', 'data', 'del'), gateiden=layr1.iden, deepdeny=True),
                    'edgetombs': runt.user.allowed(('node', 'edge', 'del'), gateiden=layr1.iden, deepdeny=True),
                }

            if all(allows.values()):
                allows = None

        self.allows = allows

        if self.opts.diff:

            async for node, path in genr:
                yield node, path

            async def diffgenr():
                async for nid, sode in runt.view.wlyr.getStorNodes():
                    node = await runt.view.getNodeByNid(nid, tombs=True)
                    if node is not None:
                        yield node, runt.initPath(node)

            genr = diffgenr()

        meta = self.meta = {'user': runt.user.iden}

        editor = None

        if doapply:
            tagcache = runt.tagcaches[runt.view.parent]
            editor = s_editor.NodeEditor(runt.view.parent, user=runt.user, meta=meta, tagcache=tagcache)

        try:
            async for node, path in genr:
                async for item in self._mergeNode(node, path, editor):
                    yield item

        finally:
            if doapply:
                editor.clear()

        runt.view.clearCache()
        if doapply and self.opts.wipe:
            await runt.view.swapLayer()

    async def _mergeNode(self, node, path, editor):

        runt = self.runt
        meta = self.meta
        core = runt.view.core
        layr0 = runt.view.wlyr
        doapply = self.doapply
        notags = self.notags
        onlytags = self.onlytags
        tagfilter = self.tagfilter
        propfilter = self.propfilter

        if node.ndef[0] == 'syn:deleted':
            node = await runt.view.getNodeByNid(node.nid, tombs=True)
            if node is None:
                return

        # the timestamp for the adds/subs of each node merge will match
        if (nodeiden := node.nid) is not None:
            nodeiden = s_common.ehex(nodeiden)

        meta['time'] = s_common.now()

        sodes = await node.getStorNodes()
        sode = sodes[0]

        subs = []

        # check all node perms first
        if self.allows is not None:
            await self._checkNodePerms(node, sode, runt, self.allows)

        form = node.form.name
        if form == 'syn:tag':
            if notags:
                await asyncio.sleep(0)
                return
        else:
            # avoid merging a tag if the node won't exist below us
            if onlytags:
                skip = True
                for undr in sodes[1:]:
                    if undr.get('valu') is not None:
                        skip = False
                        break
                    elif undr.get('antivalu') is not None:
                        break

                if skip:
                    await asyncio.sleep(0)
                    return

        protonode = None
        delnode = False
        if not onlytags or form == 'syn:tag':

            if sode.get('antivalu') is not None:
                if tagfilter is not None and form == 'syn:tag' and tagfilter(node.ndef[1]):
                    await asyncio.sleep(0)
                    return

                if not doapply:
                    await runt.printf(f'{nodeiden} delete {form} = {node.repr()}')
                else:
                    protonode = await editor.getNodeByNid(node.nid)
                    if protonode is None:
                        await asyncio.sleep(0)
                        return

                    await protonode.delEdgesN2(meta=meta)
                    await protonode.delete()

                    addedits = editor.getNodeEdits()
                    if addedits:
                        await runt.view.parent.storNodeEdits(addedits, meta=meta)

                    editor.clear()

                    if not self.opts.wipe:
                        subedits = [(s_common.int64un(node.nid), node.form.name, [(s_layer.EDIT_NODE_TOMB_DEL, ())])]
                        await runt.view.saveNodeEdits(subedits, meta=meta)

                return

            if (valu := sode.get('valu')) is not None:

                if tagfilter is not None and form == 'syn:tag' and tagfilter(valu[0]):
                    await asyncio.sleep(0)
                    return

                ctime = sode['meta']['created'][0]

                if not doapply:
                    await runt.printf(f'{nodeiden} {form} = {node.repr()}')
                    mtyp = self.runt.model.metatypes['created']
                    await runt.printf(f'{nodeiden} {form}.created = {mtyp.repr(ctime)}')
                else:
                    delnode = True
                    try:
                        nval = valu[0]
                        norm, norminfo = await node.form.type.normFromTypedValu(nval, opts=editor.view.normopts)
                        protonode = await editor.addNode(form, norm, norminfo=norminfo)
                        if protonode.node is not None and protonode.node.valu() != nval:
                            await protonode.setValue(nval)

                    except (s_exc.BadTypeValu, s_exc.IsDeprLocked) as e:
                        editor.clear()
                        await runt.warn(e.errinfo.get('mesg'))
                        await asyncio.sleep(0)
                        return

                    await protonode.setMeta('created', ctime)

            elif doapply:
                try:
                    protonode = await editor.addNode(form, node.ndef[1], norminfo={})
                except (s_exc.BadTypeValu, s_exc.IsDeprLocked) as e:
                    await runt.warn(e.errinfo.get('mesg'))
                    await asyncio.sleep(0)
                    return

            for name, (valu, stortype, virts) in sode.get('props', {}).items():

                prop = node.form.prop(name)
                if propfilter is not None:
                    if propfilter(prop.full):
                        continue

                if prop.info.get('computed'):
                    if doapply:
                        # re-derived by destination ctor; skip the set but clean up source layer
                        if not self.opts.wipe:
                            subs.append((s_layer.EDIT_PROP_DEL, (name,)))
                        continue

                if not doapply:
                    valurepr = prop.type.repr(valu)
                    await runt.printf(f'{nodeiden} {form}:{name} = {valurepr}')
                else:
                    # hand back a typed value carrying the virts it was stored with,
                    # rather than the raw stored norm: an array's members are typed
                    # (typename, valu) tuples which norm() cannot re-read, and a bare
                    # value arrives with no virts for the setter to preserve. tostor()
                    # then converts as the storm edit path does, so an array arrives
                    # as a tuple of typed members rather than a List primitive
                    valu = await s_stormtypes.tostor(prop.type.tostorm(valu, virts=virts))

                    await protonode.set(name, valu)
                    if not self.opts.wipe:
                        subs.append((s_layer.EDIT_PROP_DEL, (name,)))

            for name in sode.get('antiprops', {}).keys():
                if not doapply:
                    await runt.printf(f'{nodeiden} delete {form}:{name}')
                else:
                    await protonode.pop(name)
                    if not self.opts.wipe:
                        subs.append((s_layer.EDIT_PROP_TOMB_DEL, (name,)))

        if doapply and protonode is None:
            try:
                protonode = await editor.addNode(form, node.ndef[1], norminfo={})
            except (s_exc.BadTypeValu, s_exc.IsDeprLocked) as e:
                await runt.warn(e.errinfo.get('mesg'))
                await asyncio.sleep(0)
                return

        if not notags:
            for tag, valu in sode.get('tags', {}).items():

                if tagfilter is not None and tagfilter(tag):
                    continue

                if not doapply:
                    valurepr = ''
                    if valu != (None, None, None):
                        tagrepr = runt.model.type('ival').repr(valu)
                        valurepr = f' = {tagrepr}'
                    await runt.printf(f'{nodeiden} {form}#{tag}{valurepr}')
                else:
                    await protonode.addTag(tag, valu)
                    if not self.opts.wipe:
                        subs.append((s_layer.EDIT_TAG_DEL, (tag,)))

            for tag in sode.get('antitags', {}).keys():

                if tagfilter is not None and tagfilter(tag):
                    continue

                if not doapply:
                    await runt.printf(f'{nodeiden} delete {form}#{tag}')
                else:
                    await protonode.delTag(tag)
                    if not self.opts.wipe:
                        subs.append((s_layer.EDIT_TAG_TOMB_DEL, (tag,)))

            for tag, tagdict in sode.get('tagprops', {}).items():

                if tagfilter is not None and tagfilter(tag):
                    continue

                for prop, (valu, stortype, virts) in tagdict.items():
                    if not doapply:
                        valurepr = repr(valu)
                        await runt.printf(f'{nodeiden} {form}#{tag}:{prop} = {valurepr}')
                    else:
                        # as with a property above, the stored norm is handed back as
                        # a typed value so its virts ride along with it
                        tptype = core.model.reqTagProp(prop).type
                        tpvalu = await s_stormtypes.tostor(tptype.tostorm(valu, virts=virts))
                        await protonode.setTagProp(tag, prop, tpvalu)
                        if not self.opts.wipe:
                            subs.append((s_layer.EDIT_TAGPROP_DEL, (tag, prop)))

            for tag, tagdict in sode.get('antitagprops', {}).items():

                if tagfilter is not None and tagfilter(tag):
                    continue

                for prop in tagdict.keys():
                    if not doapply:
                        await runt.printf(f'{nodeiden} delete {form}#{tag}:{prop}')
                    else:
                        await protonode.delTagProp(tag, prop)
                        if not self.opts.wipe:
                            subs.append((s_layer.EDIT_TAGPROP_TOMB_DEL, (tag, prop)))

        if not onlytags or form == 'syn:tag':

            async for abrv, valu, tomb in s_coro.pause(layr0.iterNodeData(node.nid)):
                name = core.getAbrvIndx(abrv)[0]
                if tomb:
                    if not doapply:
                        await runt.printf(f'{nodeiden} delete {form} DATA {name}')
                    else:
                        await protonode.popData(name)
                        if not self.opts.wipe:
                            subs.append((s_layer.EDIT_NODEDATA_TOMB_DEL, (name,)))
                else:
                    if not doapply:
                        valurepr = repr(valu)
                        await runt.printf(f'{nodeiden} {form} DATA {name} = {valurepr}')
                    else:
                        await protonode.setData(name, valu)
                        if not self.opts.wipe:
                            subs.append((s_layer.EDIT_NODEDATA_DEL, (name,)))

            async for abrv, n2nid, tomb in s_coro.pause(layr0.iterNodeEdgesN1(node.nid)):
                verb = core.getAbrvIndx(abrv)[0]
                if tomb:
                    if not doapply:
                        dest = core.getNidNdef(n2nid)
                        await runt.printf(f'{nodeiden} delete {form} -({verb})> {dest}')
                    else:
                        await protonode.delEdge(verb, n2nid)
                        if not self.opts.wipe:
                            subs.append((s_layer.EDIT_EDGE_TOMB_DEL, (verb, s_common.int64un(n2nid))))
                else:
                    if not doapply:
                        dest = core.getNidNdef(n2nid)
                        await runt.printf(f'{nodeiden} {form} +({verb})> {dest}')
                    else:
                        await protonode.addEdge(verb, n2nid)
                        if not self.opts.wipe:
                            subs.append((s_layer.EDIT_EDGE_DEL, (verb, s_common.int64un(n2nid))))

        if delnode and not self.opts.wipe:
            subs.append((s_layer.EDIT_NODE_DEL, ()))

        if doapply:
            await editor.flushEdits()

            if subs:
                subedits = [(s_common.int64un(node.nid), node.form.name, subs)]
                await runt.view.saveNodeEdits(subedits, meta=meta)

        if node.hasvalu():
            yield node, path

class MoveNodesCmd(Cmd):
    '''
    Move storage nodes between layers.

    Storage nodes will be removed from the source layers and the resulting
    storage node in the destination layer will contain the merged values (merged
    in bottom up layer order by default).

    By default, when the resulting merged value is a tombstone, any current value
    in the destination layer will be deleted and the tombstone will be removed. The
    --preserve-tombstones option may be used to add the tombstone to the destination
    layer in addition to deleting any current value.

    Examples:

        // Move storage nodes for ou:org nodes to the top layer
        ou:org | movenodes --apply

        // Print out what the movenodes command *would* do but dont.
        ou:org | movenodes

        // In a view with many layers, only move storage nodes from the bottom layer
        // to the top layer.
        $layers = $lib.view.get().layers
        $top = $layers.0.iden
        $bot = $layers."-1".iden

        ou:org | movenodes --srclayers $bot --destlayer $top

        // In a view with many layers, move storage nodes to the top layer and
        // prioritize values from the bottom layer over the other layers.
        $layers = $lib.view.get().layers
        $top = $layers.0.iden
        $mid = $layers.1.iden
        $bot = $layers.2.iden

        ou:org | movenodes --precedence $bot $top $mid
    '''
    name = 'movenodes'

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('--apply', default=False, action='store_true',
                          help='Execute the move changes.')
        pars.add_argument('--srclayers', default=None, nargs='*',
                          help='Specify layers to move storage nodes from (defaults to all below the top layer)')
        pars.add_argument('--destlayer', default=None,
                          help='Layer to move storage nodes to (defaults to the top layer)')
        pars.add_argument('--precedence', default=None, nargs='*',
                          help='Layer precedence for resolving conflicts (defaults to bottom up)')
        pars.add_argument('--preserve-tombstones', default=False, action='store_true',
                          help='Add tombstones to the destination layer in addition to deleting the current value.')
        return pars

    async def _checkNodePerms(self, node, sodes):

        for layr, sode in sodes.items():
            if layr == self.destlayr:
                continue

            if sode.get('valu') is not None:
                self.runt.confirm(('node', 'del', node.form.name), gateiden=layr)
                self.runt.confirm(('node', 'add', node.form.name), gateiden=self.destlayr)

            if sode.get('antivalu') is not None:
                self.runt.confirm(('node', 'del', node.form.name), gateiden=self.destlayr)

            for name in sode.get('props', {}).keys():
                prop = node.form.prop(name)
                self.runt.confirmPropDel(prop, layriden=layr)
                self.runt.confirmPropSet(prop, layriden=self.destlayr)

            for name in sode.get('antiprops', {}).keys():
                prop = node.form.prop(name)
                self.runt.confirmPropDel(prop, layriden=self.destlayr)

            for tag in sode.get('tags', {}).keys():
                tagperm = tuple(tag.split('.'))
                self.runt.confirm(('node', 'tag', 'del') + tagperm, gateiden=layr)
                self.runt.confirm(('node', 'tag', 'add') + tagperm, gateiden=self.destlayr)

            for tag in sode.get('antitags', {}).keys():
                tagperm = tuple(tag.split('.'))
                self.runt.confirm(('node', 'tag', 'del') + tagperm, gateiden=self.destlayr)

            for tag, tagdict in sode.get('tagprops', {}).items():
                for prop in tagdict.keys():
                    tagperm = tuple(tag.split('.'))
                    self.runt.confirm(('node', 'tag', 'del') + tagperm, gateiden=layr)
                    self.runt.confirm(('node', 'tag', 'add') + tagperm, gateiden=self.destlayr)

            for tag, tagdict in sode.get('antitagprops', {}).items():
                for prop in tagdict.keys():
                    tagperm = tuple(tag.split('.'))
                    self.runt.confirm(('node', 'tag', 'del') + tagperm, gateiden=self.destlayr)

            async for abrv, tomb in self.lyrs[layr].iterNodeDataKeys(node.nid):
                name = self.core.getAbrvIndx(abrv)[0]
                if tomb:
                    self.runt.confirm(('node', 'data', 'del', name), gateiden=self.destlayr)
                else:
                    self.runt.confirm(('node', 'data', 'del', name), gateiden=layr)
                    self.runt.confirm(('node', 'data', 'set', name), gateiden=self.destlayr)

            for verb in sode.get('n1verbs', {}).keys():
                self.runt.confirm(('node', 'edge', 'del', verb), gateiden=layr)
                self.runt.confirm(('node', 'edge', 'add', verb), gateiden=self.destlayr)

            for verb in sode.get('n1antiverbs', {}).keys():
                self.runt.confirm(('node', 'edge', 'del', verb), gateiden=self.destlayr)

    async def execStormCmd(self, runt, genr):

        if not self.runtsafe:
            mesg = 'movenodes arguments must be runtsafe.'
            raise s_exc.StormRuntimeError(mesg=mesg)

        if len(runt.view.layers) < 2:
            mesg = 'You may only move nodes in views with multiple layers.'
            raise s_exc.StormRuntimeError(mesg=mesg)

        layridens = {layr.iden: layr for layr in runt.view.layers}

        if self.opts.srclayers:
            srclayrs = self.opts.srclayers
            for layr in srclayrs:
                if layr not in layridens:
                    mesg = f'No layer with iden {layr} in this view, cannot move nodes.'
                    raise s_exc.BadArg(mesg=mesg, layr=layr)
        else:
            srclayrs = [layr.iden for layr in runt.view.layers[1:]]

        if self.opts.destlayer:
            self.destlayr = self.opts.destlayer
            if self.destlayr not in layridens:
                mesg = f'No layer with iden {self.destlayr} in this view, cannot move nodes.'
                raise s_exc.BadArg(mesg=mesg, layr=self.destlayr)
        else:
            self.destlayr = runt.view.wlyr.iden

        if self.destlayr in srclayrs:
            mesg = f'Source layer {self.destlayr} cannot also be the destination layer.'
            raise s_exc.BadArg(mesg=mesg)

        self.adds = []
        self.subs = {}
        self.lyrs = {}
        self.runt = runt
        self.core = self.runt.view.core

        if self.opts.precedence:
            layrlist = srclayrs + [self.destlayr]
            for layr in self.opts.precedence:
                if layr not in layridens:
                    mesg = f'No layer with iden {layr} in this view, cannot be used to specify precedence.'
                    raise s_exc.BadArg(mesg=mesg, layr=layr)
                if layr not in layrlist:
                    mesg = f'Layer {layr} in precedence is not in the set of source/destination layers.'
                    raise s_exc.BadArg(mesg=mesg, layr=layr)

                layrlist.remove(layr)

            if len(layrlist) > 0:
                mesg = 'All source layers and the destination layer must be included when ' \
                       f'specifying precedence (missing {layrlist}).'
                raise s_exc.BadArg(mesg=mesg, layrlist=layrlist)
            layerord = self.opts.precedence
        else:
            layerord = layridens.keys()

        for layr in layerord:
            if layr == self.destlayr or layr in srclayrs:
                self.lyrs[layr] = layridens[layr]

            if layr in srclayrs:
                self.subs[layr] = []

        async for node, path in genr:

            # the timestamp for the adds/subs of each node merge will match
            if (nodeiden := node.nid) is not None:
                nodeiden = s_common.ehex(nodeiden)

            meta = {'user': runt.user.iden, 'time': s_common.now()}

            sodes = {}
            for layr in self.lyrs.keys():
                sodes[layr] = self.lyrs[layr].getStorNode(node.nid)

            destsode = sodes[self.destlayr]

            # check all perms
            if self.opts.apply:
                await self._checkNodePerms(node, sodes)

            addnode = False
            delnode = False
            delnodes = []
            for layr, sode in sodes.items():

                valu = sode.get('valu')
                if valu is not None:
                    valurepr = node.form.type.repr(valu[0])
                    if not layr == self.destlayr:
                        if not self.opts.apply:
                            await runt.printf(f'{self.destlayr} add {nodeiden} {node.form.name} = {valurepr}')
                            await runt.printf(f'{layr} delete {nodeiden} {node.form.name} = {valurepr}')
                        else:
                            if not addnode and not delnode:
                                self.adds.append((s_layer.EDIT_NODE_ADD, valu))
                            delnodes.append((layr, valu))

                    if not delnode:
                        addnode = True

                    continue

                if sode.get('antivalu') is not None:
                    if not addnode:
                        delnode = True

                    if not layr == self.destlayr:
                        if not self.opts.apply:
                            if (valu := destsode.get('valu')) is not None:
                                valurepr = node.form.type.repr(valu[0])

                                await runt.printf(f'{self.destlayr} delete {nodeiden} {node.form.name} = {valurepr}')
                            await runt.printf(f'{layr} delete tombstone {nodeiden} {node.form.name}')

                            if self.opts.preserve_tombstones:
                                await runt.printf(f'{self.destlayr} tombstone {nodeiden} {node.form.name}')

                        else:
                            self.subs[layr].append((s_layer.EDIT_NODE_TOMB_DEL, ()))

            await self._moveMeta(node, sodes, meta, delnode, nodeiden)
            await self._moveProps(node, sodes, meta, delnode, nodeiden)
            await self._moveTags(node, sodes, meta, delnode, nodeiden)
            await self._moveTagProps(node, sodes, meta, delnode, nodeiden)
            await self._moveNodeData(node, meta, delnode, nodeiden)
            await self._moveEdges(node, meta, delnode, nodeiden)

            for layr, valu in delnodes:
                edit = [(s_common.int64un(node.nid), node.form.name, [(s_layer.EDIT_NODE_DEL, ())])]
                await self.lyrs[layr].saveNodeEdits(edit, meta=meta)

            if delnode and destsode.get('antivalu') is None:
                if (valu := destsode.get('valu')) is not None:
                    self.adds.append((s_layer.EDIT_NODE_DEL, ()))

                if (tags := destsode.get('tags')) is not None:
                    for name in sorted(tags.keys(), key=lambda t: len(t), reverse=True):
                        self.adds.append((s_layer.EDIT_TAG_DEL, (name,)))

                if (props := destsode.get('props')) is not None:
                    for name, stortype in props.items():
                        self.adds.append((s_layer.EDIT_PROP_DEL, (name,)))

                if (tagprops := destsode.get('tagprops')) is not None:
                    for tag, props in tagprops.items():
                        for name, stortype in props.items():
                            self.adds.append((s_layer.EDIT_TAGPROP_DEL, (tag, name)))

                if self.opts.preserve_tombstones:
                    # a whole node tombstone subsumes the dest layer's part of node tombstones
                    self.adds.append((s_layer.EDIT_NODE_TOMB, ()))

                await self._sync(node, meta)

            # yield the node if it still has a value
            if node.hasvalu():
                yield node, path

    async def _sync(self, node, meta):

        if not self.opts.apply:
            return

        intnid = s_common.int64un(node.nid)

        if self.adds:
            addedits = [(intnid, node.form.name, self.adds)]
            await self.lyrs[self.destlayr].saveNodeEdits(addedits, meta=meta)
            self.adds.clear()

        for srclayr, edits in self.subs.items():
            if edits:
                subedits = [(intnid, node.form.name, edits)]
                await self.lyrs[srclayr].saveNodeEdits(subedits, meta=meta)
                edits.clear()

    async def _moveMeta(self, node, sodes, meta, delnode, nodeiden):

        movevals = {}
        form = node.form.name

        for layr, sode in sodes.items():
            if (mdict := sode.get('meta')) is None or (valu := mdict.get('created')) is None:
                continue

            if (oldv := movevals.get('created')) is not s_common.novalu:
                if oldv is None:
                    movevals['created'] = valu[0]
                else:
                    movevals['created'] = min(valu[0], oldv)

        if not delnode:
            for name, valu in movevals.items():
                if not self.opts.apply:
                    valurepr = self.runt.model.metatypes[name].repr(valu)
                    await self.runt.printf(f'{self.destlayr} set {nodeiden} {form}.{name} = {valurepr}')
                else:
                    stortype = self.runt.model.metatypes[name].stortype
                    self.adds.append((s_layer.EDIT_META_SET, (name, valu, stortype)))

        await self._sync(node, meta)

    async def _moveProps(self, node, sodes, meta, delnode, nodeiden):

        movevals = {}
        virtvals = {}
        form = node.form.name

        for layr, sode in sodes.items():

            for name, (valu, stortype, virts) in sode.get('props', {}).items():

                if name not in virtvals:
                    # the layers are walked in precedence order, so the first layer to
                    # carry the prop is the one whose virts ride along with the merged
                    # value. the hidden storage virts are dropped here and re-derived
                    # from the merged value below, since they describe the value they
                    # were stored with and a merge may produce a different one
                    if virts is not None:
                        virts = {vkey: vval for (vkey, vval) in virts.items() if vkey[0] != '_'}

                    virtvals[name] = virts or None

                if (oldv := movevals.get(name)) is not s_common.novalu:
                    if oldv is None:
                        movevals[name] = valu
                    else:
                        movevals[name] = node.form.prop(name).type.merge(valu, oldv)

                if not layr == self.destlayr:
                    if not self.opts.apply:
                        valurepr = node.form.prop(name).type.repr(valu)
                        await self.runt.printf(f'{layr} delete {nodeiden} {form}:{name} = {valurepr}')
                    else:
                        self.subs[layr].append((s_layer.EDIT_PROP_DEL, (name,)))

            for name in sode.get('antiprops', {}).keys():

                if (oldv := movevals.get(name)) is None:
                    movevals[name] = s_common.novalu

                if not layr == self.destlayr:
                    if not self.opts.apply:
                        await self.runt.printf(f'{layr} delete tombstone {nodeiden} {form}:{name}')
                    else:
                        self.subs[layr].append((s_layer.EDIT_PROP_TOMB_DEL, (name,)))

        if not delnode:
            destprops = sodes[self.destlayr].get('props')

            for name, valu in movevals.items():
                if valu is not s_common.novalu:
                    if not self.opts.apply:
                        valurepr = node.form.prop(name).type.repr(valu)
                        await self.runt.printf(f'{self.destlayr} set {nodeiden} {form}:{name} = {valurepr}')
                    else:
                        # derive the stortype and hidden storage virts from the merged
                        # value. they must describe the value they are stored with, and
                        # merge() may pick another layer's value or synthesize a new one
                        ptyp = node.form.prop(name).type
                        stortype, virts = ptyp.getStorInfo(valu, virts=virtvals.get(name))

                        self.adds.append((s_layer.EDIT_PROP_SET, (name, valu, stortype, virts)))
                else:
                    if destprops is not None and (destvalu := destprops.get(name)) is not None:
                        if not self.opts.apply:
                            valurepr = node.form.prop(name).type.repr(destvalu[0])
                            await self.runt.printf(f'{self.destlayr} delete {nodeiden} {form}:{name} = {valurepr}')
                        else:
                            self.adds.append((s_layer.EDIT_PROP_DEL, (name,)))

                    if self.opts.preserve_tombstones:
                        if not self.opts.apply:
                            await self.runt.printf(f'{self.destlayr} tombstone {nodeiden} {form}:{name}')
                        else:
                            self.adds.append((s_layer.EDIT_PROP_TOMB, (name,)))

        await self._sync(node, meta)

    async def _moveTags(self, node, sodes, meta, delnode, nodeiden):

        tagvals = {}
        tagtype = self.runt.model.type('ival')
        form = node.form.name

        for layr, sode in sodes.items():

            for tag, valu in sode.get('tags', {}).items():

                if (oldv := tagvals.get(tag)) is not s_common.novalu:
                    if (oldv := tagvals.get(tag)) is None or oldv == (None, None, None):
                        tagvals[tag] = valu
                    elif valu == (None, None, None):
                        tagvals[tag] = oldv
                    else:
                        tagvals[tag] = tagtype.merge(oldv, valu)

                if not layr == self.destlayr:
                    if not self.opts.apply:
                        valurepr = ''
                        if valu != (None, None, None):
                            valurepr = f' = {tagtype.repr(valu)}'
                        await self.runt.printf(f'{layr} delete {nodeiden} {form}#{tag}{valurepr}')
                    else:
                        self.subs[layr].append((s_layer.EDIT_TAG_DEL, (tag,)))

            for tag in sode.get('antitags', {}).keys():

                if (oldv := tagvals.get(tag)) is None:
                    tagvals[tag] = s_common.novalu

                if not layr == self.destlayr:
                    if not self.opts.apply:
                        await self.runt.printf(f'{layr} delete tombstone {nodeiden} {form}#{tag}')
                    else:
                        self.subs[layr].append((s_layer.EDIT_TAG_TOMB_DEL, (tag,)))

        if not delnode:
            desttags = sodes[self.destlayr].get('tags')

            for tag, valu in tagvals.items():
                if valu is not s_common.novalu:
                    if not self.opts.apply:
                        valurepr = ''
                        if valu != (None, None, None):
                            valurepr = f' = {tagtype.repr(valu)}'

                        await self.runt.printf(f'{self.destlayr} set {nodeiden} {form}#{tag}{valurepr}')
                    else:
                        self.adds.append((s_layer.EDIT_TAG_SET, (tag, valu,)))

                else:
                    if desttags is not None and (destvalu := desttags.get(tag)) is not None:
                        if not self.opts.apply:
                            valurepr = ''
                            if valu != (None, None, None):
                                valurepr = f' = {tagtype.repr(destvalu)}'
                            await self.runt.printf(f'{self.destlayr} delete {nodeiden} {form}#{tag}{valurepr}')
                        else:
                            self.adds.append((s_layer.EDIT_TAG_DEL, (tag,)))

                    if self.opts.preserve_tombstones:
                        if not self.opts.apply:
                            await self.runt.printf(f'{self.destlayr} tombstone {nodeiden} {form}#{tag}')
                        else:
                            self.adds.append((s_layer.EDIT_TAG_TOMB, (tag,)))

        await self._sync(node, meta)

    async def _moveTagProps(self, node, sodes, meta, delnode, nodeiden):

        movevals = {}
        virtvals = {}
        form = node.form.name

        for layr, sode in sodes.items():

            for tag, tagdict in sode.get('tagprops', {}).items():
                for prop, (valu, stortype, virts) in tagdict.items():

                    name = (tag, prop)

                    if name not in virtvals:
                        # as in _moveProps: the layers are walked in precedence order, so
                        # the first layer to carry the tagprop is the one whose virts ride
                        # along with the merged value. a tagprop is never poly or array, so
                        # there are no hidden storage virts to re-derive here
                        virtvals[name] = virts

                    if (oldv := movevals.get(name)) is not s_common.novalu:
                        if oldv is None:
                            movevals[name] = valu
                        else:
                            movevals[name] = self.core.model.tagprop(prop).type.merge(valu, oldv)

                    if not layr == self.destlayr:
                        if not self.opts.apply:
                            tptype = self.core.model.tagprop(prop).type
                            valurepr = tptype.repr(valu)
                            mesg = f'{layr} delete {nodeiden} {form}#{tag}:{prop} = {valurepr}'
                            await self.runt.printf(mesg)
                        else:
                            self.subs[layr].append((s_layer.EDIT_TAGPROP_DEL, (tag, prop)))

            for tag, tagdict in sode.get('antitagprops', {}).items():
                for prop in tagdict.keys():
                    name = (tag, prop)

                    if (oldv := movevals.get(name)) is None:
                        movevals[name] = s_common.novalu

                    if not layr == self.destlayr:
                        if not self.opts.apply:
                            await self.runt.printf(f'{layr} delete tombstone {nodeiden} {form}#{tag}:{prop}')
                        else:
                            self.subs[layr].append((s_layer.EDIT_TAGPROP_TOMB_DEL, (tag, prop)))

        if not delnode:
            destdict = sodes[self.destlayr].get('tagprops')

            for (tag, prop), valu in movevals.items():
                if valu is not s_common.novalu:
                    tptype = self.core.model.tagprop(prop).type
                    if not self.opts.apply:
                        valurepr = tptype.repr(valu)
                        mesg = f'{self.destlayr} set {nodeiden} {form}#{tag}:{prop} = {valurepr}'
                        await self.runt.printf(mesg)
                    else:
                        edit = (tag, prop, valu, tptype.stortype, virtvals.get((tag, prop)))
                        self.adds.append((s_layer.EDIT_TAGPROP_SET, edit))

                else:
                    if destdict is not None and (destprops := destdict.get(tag)) is not None:
                        if (destvalu := destprops.get(prop)) is not None:
                            if not self.opts.apply:
                                tptype = self.core.model.tagprop(prop).type
                                valurepr = tptype.repr(destvalu[0])
                                mesg = f'{self.destlayr} delete {nodeiden} {form}#{tag}:{prop} = {valurepr}'
                                await self.runt.printf(mesg)
                            else:
                                self.adds.append((s_layer.EDIT_TAGPROP_DEL, (tag, prop)))

                    if self.opts.preserve_tombstones:
                        if not self.opts.apply:
                            await self.runt.printf(f'{self.destlayr} tombstone {nodeiden} {form}#{tag}:{prop}')
                        else:
                            self.adds.append((s_layer.EDIT_TAGPROP_TOMB, (tag, prop)))

        await self._sync(node, meta)

    async def _moveNodeData(self, node, meta, delnode, nodeiden):

        ecnt = 0
        form = node.form.name

        async def wrap_liftgenr(lidn, genr):
            async for abrv, tomb in genr:
                yield abrv, tomb, lidn

        last = None
        gens = []
        for lidn, layr in self.lyrs.items():
            gens.append(wrap_liftgenr(lidn, layr.iterNodeDataKeys(node.nid)))

        async for abrv, tomb, layr in s_common.merggenr2(gens, cmprkey=lambda x: x[0]):

            await asyncio.sleep(0)

            name = self.core.getAbrvIndx(abrv)[0]

            if not layr == self.destlayr:
                if not self.opts.apply:
                    if tomb:
                        await self.runt.printf(f'{layr} delete tombstone {nodeiden} {form} DATA {name}')
                    else:
                        await self.runt.printf(f'{layr} delete {nodeiden} {form} DATA {name}')
                else:
                    if tomb:
                        self.subs[layr].append((s_layer.EDIT_NODEDATA_TOMB_DEL, (name,)))
                    else:
                        self.subs[layr].append((s_layer.EDIT_NODEDATA_DEL, (name,)))
                    ecnt += 1

            if abrv == last:
                continue

            last = abrv

            if not delnode and not layr == self.destlayr:
                if tomb:
                    if await self.lyrs[self.destlayr].hasNodeData(node.nid, name):
                        if not self.opts.apply:
                            await self.runt.printf(f'{self.destlayr} delete {nodeiden} {form} DATA {name}')
                        else:
                            self.adds.append((s_layer.EDIT_NODEDATA_DEL, (name,)))
                            ecnt += 1

                    if self.opts.preserve_tombstones:
                        if not self.opts.apply:
                            await self.runt.printf(f'{self.destlayr} tombstone {nodeiden} {form} DATA {name}')
                        else:
                            self.adds.append((s_layer.EDIT_NODEDATA_TOMB, (name,)))
                            ecnt += 1

                else:
                    if not self.opts.apply:
                        await self.runt.printf(f'{self.destlayr} set {nodeiden} {form} DATA {name}')
                    else:
                        (_, valu, _) = await self.lyrs[layr].getNodeData(node.nid, name)
                        self.adds.append((s_layer.EDIT_NODEDATA_SET, (name, valu)))
                        ecnt += 1

            if ecnt >= 100:
                await self._sync(node, meta)
                ecnt = 0

        await self._sync(node, meta)

    async def _moveEdges(self, node, meta, delnode, nodeiden):

        ecnt = 0
        form = node.form.name

        async def wrap_liftgenr(lidn, genr):
            async for abrv, n2nid, tomb in genr:
                yield abrv, n2nid, tomb, lidn

        last = None
        gens = []
        for lidn, layr in self.lyrs.items():
            gens.append(wrap_liftgenr(lidn, layr.iterNodeEdgesN1(node.nid)))

        async for abrv, n2nid, tomb, layr in s_common.merggenr2(gens, cmprkey=lambda x: x[:2]):

            await asyncio.sleep(0)

            verb = self.core.getAbrvIndx(abrv)[0]

            if not layr == self.destlayr:
                if not self.opts.apply:
                    dest = self.core.getNidNdef(n2nid)
                    if tomb:
                        await self.runt.printf(f'{layr} delete tombstone {nodeiden} {form} -({verb})> {dest}')
                    else:
                        await self.runt.printf(f'{layr} delete {nodeiden} {form} -({verb})> {dest}')
                else:
                    if tomb:
                        self.subs[layr].append((s_layer.EDIT_EDGE_TOMB_DEL, (verb, s_common.int64un(n2nid))))
                    else:
                        self.subs[layr].append((s_layer.EDIT_EDGE_DEL, (verb, s_common.int64un(n2nid))))
                    ecnt += 1

            edge = (abrv, n2nid)
            if edge == last:
                continue

            last = edge

            if not delnode and not layr == self.destlayr:
                if tomb:
                    if await self.lyrs[self.destlayr].hasNodeEdge(node.nid, verb, n2nid):
                        if not self.opts.apply:
                            dest = self.core.getNidNdef(n2nid)
                            await self.runt.printf(f'{self.destlayr} delete {nodeiden} {form} -({verb})> {dest}')
                        else:
                            self.adds.append((s_layer.EDIT_EDGE_DEL, (verb, s_common.int64un(n2nid))))
                            ecnt += 1

                    if self.opts.preserve_tombstones:
                        if not self.opts.apply:
                            dest = self.core.getNidNdef(n2nid)
                            await self.runt.printf(f'{self.destlayr} tombstone {nodeiden} {form} -({verb})> {dest}')
                        else:
                            self.adds.append((s_layer.EDIT_EDGE_TOMB, (verb, s_common.int64un(n2nid))))
                            ecnt += 1

                else:
                    if not self.opts.apply:
                        dest = self.core.getNidNdef(n2nid)
                        await self.runt.printf(f'{self.destlayr} add {nodeiden} {form} -({verb})> {dest}')
                    else:
                        self.adds.append((s_layer.EDIT_EDGE_ADD, (verb, s_common.int64un(n2nid))))
                        ecnt += 1

            if ecnt >= 1000:
                await self._sync(node, meta)
                ecnt = 0

        await self._sync(node, meta)

class LimitCmd(Cmd):
    '''
    Limit the number of nodes generated by the query in the given position.

    Example:

        inet:ip | limit 10
    '''

    name = 'limit'
    readonly = True

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('count', type='int', help='The maximum number of nodes to yield.')
        return pars

    async def execStormCmd(self, runt, genr):

        count = 0
        async for item in genr:

            yield item
            count += 1

            if count >= self.opts.count:
                break

class UniqCmd(Cmd):
    '''
    Filter nodes by their uniq iden values.
    When this is used a Storm pipeline, only the first instance of a
    given node is allowed through the pipeline.

    A relative property or variable may also be specified, which will cause
    this command to only allow through the first node with a given value for
    that property or value rather than checking the node id.

    Examples:

        // Filter duplicate nodes after pivoting from inet:ip nodes tagged with #badstuff
        #badstuff +inet:ip ->* | uniq

        // Unique inet:ip nodes by their :asn property
        #badstuff +inet:ip | uniq :asn
    '''

    name = 'uniq'
    readonly = True

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('value', nargs='?', help='A relative property or variable to uniq by.')
        return pars

    async def execStormCmd(self, runt, genr):

        async with await s_spooled.Set.anit(dirn=self.runt.view.core.dirn) as uniqset:

            if len(self.argv) > 0:
                async for node, path in genr:

                    valu = await s_stormtypes.toprim(self.opts.value)
                    valu = s_hashitem.hashitem(valu)
                    if valu in uniqset:
                        await asyncio.sleep(0)
                        continue

                    await uniqset.add(valu)
                    yield node, path

            else:
                async for node, path in genr:

                    if (valu := node.nid) is None:
                        valu = s_hashitem.hashitem(node.ndef)

                    if valu in uniqset:
                        # all filters must sleep
                        await asyncio.sleep(0)
                        continue

                    await uniqset.add(valu)
                    yield node, path

class _RevSortKey:
    '''
    Invert a sort key so that heapq may be used as a max heap.
    '''
    __slots__ = ('key',)

    def __init__(self, key):
        self.key = key

    def __eq__(self, othr):
        return self.key == othr.key

    def __lt__(self, othr):
        return othr.key < self.key

def _sortKey(valu):
    '''
    Group a sort key by type so that values of different types are never
    compared, which would raise a TypeError for a heterogeneous result set (such
    as a property holding both strings and ints). Real numbers share a group
    so that ints and floats still order against each other.
    '''
    if isinstance(valu, (int, float)):
        return ('', valu)

    return (type(valu).__name__, valu)

def _raiseNoCompare(name):
    mesg = f'The {name} command received values which cannot be compared.'
    raise s_exc.StormRuntimeError(mesg=mesg)

def _getTypedSortKey(runt, argv, reverse):
    '''
    Resolve the sort key for a typed value using the ordering defined by its type.

    Args:
        runt (Runtime): The Storm runtime.
        argv: The (possibly typed) value to order by.
        reverse (bool): True when ordering for the lowest value.

    Returns:
        A sortable key, None if the type cannot order the value, or
        s_common.novalu if the value is not typed.
    '''
    if not isinstance(argv, s_stormtypes.Valu) or (ptyp := runt.model.type(argv.valu[0])) is None:
        return s_common.novalu

    if (key := ptyp.getSortKey(argv.valu[1], virts=argv.virts, reverse=reverse)) is s_common.novalu:
        return None

    # composite keys of different model types are grouped rather than compared
    if isinstance(key, (list, tuple)):
        return ('tuple', ptyp.name, key)

    return _sortKey(key)

async def _getMinMaxKey(runt, argv, reverse):
    '''
    Resolve the sort key used to order nodes for the min and max commands.

    Args:
        runt (Runtime): The Storm runtime.
        argv: The (possibly typed) value to order by.
        reverse (bool): True when ordering for the lowest value (the min command).

    Returns:
        A sortable key, or None if the node should be skipped.
    '''
    valu = await s_stormtypes.toprim(argv)
    if valu is None:
        return None

    if (key := _getTypedSortKey(runt, argv, reverse)) is not s_common.novalu:
        return key

    # an untyped 2/3-tuple is still treated as an interval
    if isinstance(valu, (list, tuple)):
        if valu == (None, None, None):
            return None

        ival, info = await runt.model.type('ival').norm(valu)
        return _sortKey(ival[0] if reverse else ival[1])

    return _sortKey(valu)

class MaxCmd(Cmd):
    '''
    Consume nodes and yield the nodes with the highest values for an expression.

    Notes:

        Values are ordered using the ordering defined by their type. Intervals
        order by the end being sought.
        it:version values order by epoch, major, minor, patch, and pre-release tier
        only, so versions which differ only within a pre-release tier (such as
        1.0.0-alpha.1 and 1.0.0-alpha.2) or only by build metadata compare equal.
        Values of different types are grouped by type rather than compared to each
        other; values of the same type are ordered by that type. Values which their
        type cannot order are skipped.

    Examples:

        // Yield the file:bytes node with the highest :size property
        file:bytes#foo.bar | max :size

        // Yield the file:bytes node with the highest value for $tick
        file:bytes#foo.bar +:seen ($tick, $tock) = :seen | max $tick

        // Yield the it:dev:str node with the longest length
        it:dev:str | max $lib.len($node.value)

        // Yield the two most recent inet:dns:ns records (descending order)
        inet:fqdn=vertex.link -> inet:dns:ns | max .seen --size 2

        // Yield the doc:report node with the highest :version
        doc:report | max :version

    '''

    name = 'max'
    readonly = True

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('valu', help='The property or variable to use for comparison.')
        pars.add_argument('--size', default=1,
                          help=f'The number of nodes to yield (max {MINMAX_SIZE_MAX}). Nodes are yielded in descending order.')
        return pars

    async def execStormCmd(self, runt, genr):

        size = await s_stormtypes.toint(self.opts.size)
        if size < 1:
            mesg = f'Specified size ({size}) is below the minimum (1).'
            raise s_exc.BadArg(mesg=mesg)

        if size > MINMAX_SIZE_MAX:
            mesg = f'Specified size ({size}) is above the maximum ({MINMAX_SIZE_MAX}).'
            raise s_exc.BadArg(mesg=mesg)

        # min-heap of (valu, counter, (node, path)) -- smallest valu at root so we can evict it
        heap = []
        counter = 0

        async for node, path in genr:

            if (valu := await _getMinMaxKey(self.runt, self.opts.valu, False)) is None:
                continue

            try:
                if len(heap) < size:
                    heapq.heappush(heap, (valu, counter, (node, path)))
                elif valu > heap[0][0]:
                    heapq.heapreplace(heap, (valu, counter, (node, path)))

            except TypeError:
                _raiseNoCompare(self.name)

            counter += 1

        try:
            heap.sort(key=lambda x: x[0], reverse=True)
        except TypeError:
            _raiseNoCompare(self.name)

        for _, _, item in heap:
            yield item

class MinCmd(Cmd):
    '''
    Consume nodes and yield the nodes with the lowest values for an expression.

    Notes:

        Values are ordered using the ordering defined by their type. Intervals
        order by the end being sought.
        it:version values order by epoch, major, minor, patch, and pre-release tier
        only, so versions which differ only within a pre-release tier (such as
        1.0.0-alpha.1 and 1.0.0-alpha.2) or only by build metadata compare equal.
        Values of different types are grouped by type rather than compared to each
        other; values of the same type are ordered by that type. Values which their
        type cannot order are skipped.

    Examples:

        // Yield the file:bytes node with the lowest :size property
        file:bytes#foo.bar | min :size

        // Yield the file:bytes node with the lowest value for $tick
        file:bytes#foo.bar +:seen ($tick, $tock) = :seen | min $tick

        // Yield the it:dev:str node with the shortest length
        it:dev:str | min $lib.len($node.value)

        // Yield the two oldest inet:dns:ns records (ascending order)
        inet:fqdn=vertex.link -> inet:dns:ns | min .seen --size 2

        // Yield the doc:report node with the lowest :version
        doc:report | min :version

    '''
    name = 'min'
    readonly = True

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('valu', help='The property or variable to use for comparison.')
        pars.add_argument('--size', default=1,
                          help=f'The number of nodes to yield (max {MINMAX_SIZE_MAX}). Nodes are yielded in ascending order.')
        return pars

    async def execStormCmd(self, runt, genr):

        size = await s_stormtypes.toint(self.opts.size)
        if size < 1:
            mesg = f'Specified size ({size}) is below the minimum (1).'
            raise s_exc.BadArg(mesg=mesg)

        if size > MINMAX_SIZE_MAX:
            mesg = f'Specified size ({size}) is above the maximum ({MINMAX_SIZE_MAX}).'
            raise s_exc.BadArg(mesg=mesg)

        # max-heap via negated valu -- largest valu at root so we can evict it when we find something smaller
        heap = []
        counter = 0

        async for node, path in genr:

            if (valu := await _getMinMaxKey(self.runt, self.opts.valu, True)) is None:
                continue

            try:
                if len(heap) < size:
                    heapq.heappush(heap, (_RevSortKey(valu), counter, (node, path)))
                elif valu < heap[0][0].key:
                    heapq.heapreplace(heap, (_RevSortKey(valu), counter, (node, path)))

            except TypeError:
                _raiseNoCompare(self.name)

            counter += 1

        try:
            heap.sort(key=lambda x: x[0].key)
        except TypeError:
            _raiseNoCompare(self.name)

        for _, _, item in heap:
            yield item

def _getSortValuKey(valu):
    '''
    Resolve the sort key for an untyped scalar value.

    Returns:
        A sortable key, or None if the value cannot be ordered.
    '''
    if isinstance(valu, (int, float, str, bytes)):
        return _sortKey(valu)

    return None

async def _getSortListKey(runt, items, reverse):
    '''
    Resolve the sort key for a list, ordering it element by element.

    Returns:
        A sortable key, or None if an element cannot be ordered.
    '''
    # a null element orders after set values in both directions since --reverse reverses the whole key
    nullkey = (1,) if reverse else (-1,)

    keys = []
    for item in items:

        if item is None:
            keys.append(nullkey)
            continue

        if (key := await _getSortKey(runt, item, reverse)) is None:
            return None

        keys.append((0, key))

    return ('list', tuple(keys))

async def _getSortKey(runt, argv, reverse):
    '''
    Resolve the sort key used to order nodes for the sort command.

    Args:
        runt (Runtime): The Storm runtime.
        argv: The (possibly typed) value to order by.
        reverse (bool): True when ordering ascending, which orders an interval by its minimum.

    Returns:
        A sortable key, or None if the node should trail the ordered nodes.
    '''
    # walk lists before toprim() so that typed elements order by their type
    if isinstance(argv, s_stormtypes.List):
        argv = argv.valu

    if isinstance(argv, (list, tuple)):
        return await _getSortListKey(runt, argv, reverse)

    valu = await s_stormtypes.toprim(argv)
    if valu is None:
        return None

    if (key := _getTypedSortKey(runt, argv, reverse)) is not s_common.novalu:
        return key

    return _getSortValuKey(valu)

class SortCmd(Cmd):
    '''
    Consume nodes and yield them ordered by the value of an expression.

    Notes:

        Values are ordered using the ordering defined by their type, the same as
        the min and max commands. Intervals order by their minimum, or by their
        maximum with --reverse.
        Values of different types are grouped by type rather than compared to each
        other; values of the same type are ordered by that type.
        Lists, including array properties, order element by element, with typed
        elements ordered by their type and null elements ordered after the set
        values at that position. Nodes with equal values keep their inbound order.
        Nodes without a value, or with a value or list element that cannot be
        ordered, are yielded after the ordered nodes in their inbound order.

        All inbound nodes are held in memory to be ordered, so the command raises
        a HitLimit error if it receives more than 20,000 nodes. Use the limit, max,
        or min commands to reduce the number of nodes before sorting.

    Examples:

        // Yield the phases of a plan in order of their :index
        plan:phase | sort :index

        // Yield the DNS A records for woot.com, most recently seen first
        inet:dns:a:fqdn=woot.com | sort --reverse :seen

        // Yield the it:dev:str nodes from shortest to longest
        it:dev:str | sort $lib.len($node.value)

    '''
    name = 'sort'
    readonly = True

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('valu', help='The property or variable to sort by.')
        pars.add_argument('--reverse', default=False, action='store_true',
                          help='Yield nodes in descending order.')
        return pars

    async def execStormCmd(self, runt, genr):

        sizemax = SORT_SIZE_MAX
        reverse = self.opts.reverse

        items = []
        novalu = []

        async for node, path in genr:

            if len(items) + len(novalu) >= sizemax:
                mesg = (f'The sort command is limited to {sizemax} nodes. Use the limit, max, or min '
                        'commands to reduce the number of nodes.')
                raise s_exc.HitLimit(mesg=mesg, limit=sizemax)

            # ascending uses the min key and --reverse the max key (eg for an ival)
            if (valu := await _getSortKey(self.runt, self.opts.valu, not reverse)) is None:
                novalu.append((node, path))
                continue

            items.append((valu, (node, path)))

        try:
            items.sort(key=lambda x: x[0], reverse=reverse)
        except TypeError:
            _raiseNoCompare(self.name)

        for _, item in items:
            yield item

        for item in novalu:
            yield item

class DelNodeCmd(Cmd):
    '''
    Delete nodes produced by the previous query logic.

    (no nodes are returned)

    Example

        inet:fqdn=vertex.link | delnode
    '''
    name = 'delnode'

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        forcehelp = 'Force delete even if it causes broken references (requires admin).'
        pars.add_argument('--force', default=False, action='store_true', help=forcehelp)
        pars.add_argument('--delbytes', default=False, action='store_true',
                          help='For file:bytes nodes, remove the bytes associated with the '
                               'sha256 property from the axon as well if present.')
        pars.add_argument('--deledges', default=False, action='store_true',
                          help='Delete N2 light edges before deleting the node.')
        return pars

    async def execStormCmd(self, runt, genr):

        force = await s_stormtypes.tobool(self.opts.force)
        delbytes = await s_stormtypes.tobool(self.opts.delbytes)
        deledges = await s_stormtypes.tobool(self.opts.deledges)

        if force:
            if runt.user is not None and not runt.isAdmin():
                mesg = '--force requires admin privs.'
                raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        if delbytes:
            runt.confirm(('axon', 'del'))
            axon = await runt.view.core.getAxon()

        async for node, path in genr:

            runt.layerConfirm(('node', 'del', node.form.name))

            if deledges:
                async with await s_spooled.Set.anit(dirn=self.runt.view.core.dirn) as edges:
                    seenverbs = set()

                    async for (verb, n2nid) in node.iterEdgesN2():
                        if verb not in seenverbs:
                            runt.layerConfirm(('node', 'edge', 'del', verb))
                            seenverbs.add(verb)
                        await edges.add((verb, n2nid))

                    async with self.runt.view.getEditor() as editor:
                        async for (verb, n2nid) in edges:
                            if (n2 := await editor.getNodeByNid(n2nid)) is not None:
                                if await n2.delEdge(verb, node.nid) and len(editor.protonodes) >= 1000:
                                    meta = editor.getEditorMeta()
                                    await self.runt.view.saveNodeEdits(editor.getNodeEdits(), meta=meta)
                                    editor.clear()

            if delbytes and node.form.name == 'file:bytes':
                sha256 = node.get('sha256')[1]

                await node.delete(force=force)

                if sha256:
                    sha256b = s_common.uhex(sha256)
                    await axon.del_(sha256b)
            else:
                await node.delete(force=force)

            await asyncio.sleep(0)

        # a bit odd, but we need to be detected as a generator
        if False:
            yield

class MoveTagCmd(Cmd):
    '''
    Rename an entire tag tree and preserve time intervals.

    Example:

        movetag foo.bar baz.faz.bar
    '''
    name = 'movetag'

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('oldtag', help='The tag tree to rename.')
        pars.add_argument('newtag', help='The new tag tree name.')
        return pars

    async def execStormCmd(self, runt, genr):

        if not self.runtsafe:
            mesg = 'movetag arguments must be runtsafe.'
            raise s_exc.StormRuntimeError(mesg=mesg)

        view = runt.view

        opts = {'vars': {'tag': self.opts.oldtag}}
        nodes = await view.nodes('syn:tag=$tag', opts=opts)

        if not nodes:
            raise s_exc.BadArg(mesg='Cannot move a tag which does not exist.',
                                   oldtag=self.opts.oldtag)
        oldt = nodes[0]
        oldstr = oldt.ndef[1]
        oldsize = len(oldstr)
        oldparts = oldstr.split('.')
        noldparts = len(oldparts)

        newname, newinfo = await view.core.getTagNorm(await s_stormtypes.tostr(self.opts.newtag))
        newparts = newname.split('.')

        runt.layerConfirm(('node', 'tag', 'del', *oldparts))
        runt.layerConfirm(('node', 'tag', 'add', *newparts))

        newt = await view.addNode('syn:tag', newname, norminfo=newinfo)
        newstr = newt.ndef[1]

        if oldstr == newstr:
            raise s_exc.BadArg(mesg='Cannot retag a tag to the same valu.',
                                   newtag=newstr, oldtag=oldstr)

        # do some sanity checking on the new tag to make sure we're not creating a loop
        tagcycle = [newstr]
        isnow = newt.get('isnow')
        while isnow:
            if isnow[1] in tagcycle:
                raise s_exc.BadArg(mesg=f'Pre-existing cycle detected when moving {oldstr} to tag {newstr}',
                                       cycle=tagcycle)
            tagcycle.append(isnow[1])
            newtag = await view.addNode('syn:tag', isnow[1])
            isnow = newtag.get('isnow')
            await asyncio.sleep(0)

        if oldstr in tagcycle:
            raise s_exc.BadArg(mesg=f'Tag cycle detected when moving tag {oldstr} to tag {newstr}',
                                   cycle=tagcycle)

        retag = {oldstr: newstr}

        # first we set all the syn:tag:isnow props
        oldtag = self.opts.oldtag.strip('#')

        doctype = newt.form.prop('doc').type
        docurltype = newt.form.prop('doc:url').type
        titletype = newt.form.prop('title').type

        async for node in view.nodesByPropValu('syn:tag', '^=', oldtag):

            tagstr = node.ndef[1]
            tagparts = tagstr.split('.')
            # Are we in the same tree?
            if tagparts[:noldparts] != oldparts:
                continue

            newtag = newstr + tagstr[oldsize:]

            newnode = await view.addNode('syn:tag', newtag)

            olddoc = node.getWithVirts('doc')
            if olddoc[0] is not None:
                await newnode.set('doc', doctype.tostorm(*olddoc))

            olddocurl = node.getWithVirts('doc:url')
            if olddocurl[0] is not None:
                await newnode.set('doc:url', docurltype.tostorm(*olddocurl))

            oldtitle = node.getWithVirts('title')
            if oldtitle[0] is not None:
                await newnode.set('title', titletype.tostorm(*oldtitle))

            # Copy any tags over to the newnode if any are present.
            for k, v in node.getTags():
                await newnode.addTag(k, v)
                await asyncio.sleep(0)

            retag[tagstr] = newtag
            await node.set('isnow', newtag)
            runt.tagcaches[view].pop(tagstr)

        # now we re-tag all the nodes...
        count = 0
        async for node in view.nodesByTag(oldstr):

            count += 1

            tags = node.getTags()
            tags.sort(reverse=True)

            for name, valu in tags:

                newt = retag.get(name)
                if newt is None:
                    await asyncio.sleep(0)
                    continue

                # Capture tagprop information before moving tags
                tgfo = {tagp: node.getTagProp(name, tagp) for tagp in node.getTagProps(name)}

                # Move the tags
                await node.delTag(name)
                await node.addTag(newt, valu=valu)

                # re-apply any captured tagprop data
                for tagp, tagp_valu in tgfo.items():
                    await node.setTagProp(newt, tagp, tagp_valu)

        await runt.printf(f'moved tags on {count} nodes.')

        async for node, path in genr:
            yield node, path

class SpinCmd(Cmd):
    '''
    Iterate through all query results, but do not yield any.
    This can be used to operate on many nodes without returning any.

    Example:

        foo:bar:size=20 [ +#hehe ] | spin

    '''
    name = 'spin'
    readonly = True

    async def execStormCmd(self, runt, genr):

        if False:  # make this method an async generator function
            yield None

        async for node, path in genr:
            await asyncio.sleep(0)

class CountCmd(Cmd):
    '''
    Iterate through query results, and print the resulting number of nodes
    which were lifted. This does not yield the nodes counted, unless the
    --yield switch is provided.

    Example:

        // Count the number of IPV4 nodes with a given ASN.
        inet:ip:asn=20 | count

        // Count the number of IPV4 nodes with a given ASN and yield them.
        inet:ip:asn=20 | count --yield

    '''
    name = 'count'
    readonly = True

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('--yield', default=False, action='store_true',
                          dest='yieldnodes', help='Yield inbound nodes.')
        return pars

    async def execStormCmd(self, runt, genr):

        i = 0
        async for item in genr:
            if self.opts.yieldnodes:
                yield item
            i += 1

        await runt.printf(f'Counted {i} nodes.')

class SleepCmd(Cmd):
    '''
    Introduce a delay between returning each result for the storm query.

    Example:

        #foo.bar | sleep 0.5

    '''
    name = 'sleep'
    readonly = True

    async def execStormCmd(self, runt, genr):
        async for item in genr:
            yield item
            await self.runt.waitfini(self.opts.delay)

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('delay', type='float', default=1, help='Delay in floating point seconds.')
        return pars

class GraphCmd(Cmd):
    '''
    Generate a subgraph from the given input nodes and command line options.

    Example:

        Using the graph command::

            inet:fqdn | graph
                        --degrees 2
                        --filter { -#nope }
                        --pivot { <(seen)- meta:source }
                        --form-pivot inet:fqdn {<- * | limit 20}
                        --form-pivot inet:fqdn {-> * | limit 20}
                        --form-filter inet:fqdn {-inet:fqdn:issuffix=1}
                        --form-pivot syn:tag {-> *}
                        --form-pivot * {-> #}

    '''
    name = 'graph'

    def getArgParser(self):

        pars = Cmd.getArgParser(self)
        pars.add_argument('--degrees', type='int', default=1, help='How many degrees to graph out.')

        pars.add_argument('--pivot', default=[], action='append',
                          help='Specify a storm pivot for all nodes. (must quote)')
        pars.add_argument('--filter', default=[], action='append',
                          help='Specify a storm filter for all nodes. (must quote)')

        pars.add_argument('--no-edges', default=False, action='store_true',
                          help='Do not include light weight edges in the per-node output.')
        pars.add_argument('--form-pivot', default=[], nargs=2, action='append',
                          help='Specify a <form> <pivot> form specific pivot.')
        pars.add_argument('--form-filter', default=[], nargs=2, action='append',
                          help='Specify a <form> <filter> form specific filter.')

        pars.add_argument('--no-refs', default=False, action='store_true',
                          help='Disable automatic in-model pivoting with node.getNodeRefs().')

        pars.add_argument('--yield-filtered', default=False, action='store_true', dest='yieldfiltered',
                          help='Yield nodes which would be filtered. This still performs pivots to collect edge data,'
                               'but does not yield pivoted nodes.')
        pars.add_argument('--no-filter-input', default=True, action='store_false', dest='filterinput',
                          help='Do not drop input nodes if they would match a filter.')

        return pars

    async def execStormCmd(self, runt, genr):

        if not self.runtsafe:
            mesg = 'graph arguments must be runtsafe.'
            raise s_exc.StormRuntimeError(mesg=mesg)

        rules = {
            'degrees': self.opts.degrees,

            'pivots': [],
            'filters': [],

            'forms': {},

            'refs': not self.opts.no_refs,
            'filterinput': self.opts.filterinput,
            'yieldfiltered': self.opts.yieldfiltered,

        }

        if self.opts.no_edges:
            rules['edges'] = False

        for pivo in self.opts.pivot:
            rules['pivots'].append(await s_stormtypes.tostr(pivo))

        for filt in self.opts.filter:
            rules['filters'].append(await s_stormtypes.tostr(filt))

        for name, pivo in self.opts.form_pivot:

            formrule = rules['forms'].get(name)
            if formrule is None:
                formrule = {'pivots': [], 'filters': []}
                rules['forms'][name] = formrule

            formrule['pivots'].append(await s_stormtypes.tostr(pivo))

        for name, filt in self.opts.form_filter:

            formrule = rules['forms'].get(name)
            if formrule is None:
                formrule = {'pivots': [], 'filters': []}
                rules['forms'][name] = formrule

            formrule['filters'].append(await s_stormtypes.tostr(filt))

        subg = s_ast.SubGraph(rules)

        async for node, path in subg.run(runt, genr):
            yield node, path

class ViewExecCmd(Cmd):
    '''
    Execute a storm query in a different view.

    NOTE: Variables are passed through but nodes are not. The behavior of this command may be
    non-intuitive in relation to the way storm normally operates. For further information on
    behavior and limitations when using `view.exec`, reference the `view.exec` section of the
    Synapse User Guide: https://v.vtx.lk/view-exec.

    Examples:

        // Move some tagged nodes to another view
        inet:fqdn#foo.bar $fqdn=$node.value | view.exec 95d5f31f0fb414d2b00069d3b1ee64c6 { [ inet:fqdn=$fqdn ] }
    '''

    name = 'view.exec'
    readonly = True
    events = (
        'print',
        'warn',
        'input',
        'storm:fire',
        'csv:row',
    )

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('view', help='The GUID of the view in which the query will execute.')
        pars.add_argument('storm', help='The storm query to execute on the view.')
        return pars

    async def execStormCmd(self, runt, genr):

        # nodes may not pass across views, but their path vars may
        node = None
        async for node, path in genr:

            view = await s_stormtypes.tostr(self.opts.view)
            text = await s_stormtypes.tostr(self.opts.storm)

            opts = {
                'vars': path.vars,
                'view': view,
            }

            query = await runt.getStormQuery(text)
            async with runt.getSubRuntime(query, opts=opts) as subr:
                subr.bus = subr
                subr._warnonce_keys = runt.bus._warnonce_keys
                with subr.onWithMulti(self.events, runt.bus.dist) as filtrunt:
                    try:
                        async for item in filtrunt.execute():
                            await asyncio.sleep(0)
                    finally:
                        # finalize while forwarding is still installed
                        await subr.finiStormObjs()

            yield node, path

        if node is None and self.runtsafe:
            view = await s_stormtypes.tostr(self.opts.view)
            text = await s_stormtypes.tostr(self.opts.storm)
            query = await runt.getStormQuery(text)

            opts = {'view': view}
            async with runt.getSubRuntime(query, opts=opts) as subr:
                subr.bus = subr
                subr._warnonce_keys = runt.bus._warnonce_keys
                with subr.onWithMulti(self.events, runt.bus.dist) as filtrunt:
                    try:
                        async for item in filtrunt.execute():
                            await asyncio.sleep(0)
                    finally:
                        # finalize while forwarding is still installed
                        await subr.finiStormObjs()

class BackgroundCmd(Cmd):
    '''
    Execute a query pipeline as a background task.
    NOTE: Variables are passed through but nodes are not.
    '''
    name = 'background'

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('query', help='The query to execute in the background.')
        return pars

    async def execStormTask(self, query, opts):

        core = self.runt.view.core
        user = core._userFromOpts(opts)
        info = {'query': query.text,
                'view': opts['view'],
                'background': True}

        await core.boss.promote('storm', user=user, info=info)

        async with core.getStormRuntime(query, opts=opts) as runt:
            async for item in runt.execute():
                await asyncio.sleep(0)

    async def execStormCmd(self, runt, genr):

        if not self.runtsafe:
            mesg = 'The background query must be runtsafe.'
            raise s_exc.StormRuntimeError(mesg=mesg)

        async for item in genr:
            yield item

        _query = await s_stormtypes.tostr(self.opts.query)
        query = await runt.getStormQuery(_query)

        # make sure the subquery *could* have run
        async with runt.getSubRuntime(query) as subr:
            query.validate(subr)

        runtprims = await s_stormtypes.toprim(self.runt.getScopeVars(), use_list=True)
        runtvars = {k: v for (k, v) in runtprims.items() if s_msgpack.isok(v)}

        opts = {
            'user': runt.user.iden,
            'view': runt.view.iden,
            'vars': runtvars,
        }

        coro = self.execStormTask(query, opts)
        runt.view.core.schedCoro(coro)

class ParallelCmd(Cmd):
    '''
    Execute part of a query pipeline in parallel.
    This can be useful to minimize round-trip delay during enrichments.

    Examples:
        inet:ip#foo | parallel { $place = $lib.import(foobar).lookup(:latlong) [ :place=$place ] }

    NOTE: Storm variables set within the parallel query pipelines do not interact.

    NOTE: If there are inbound nodes to the parallel command, parallel pipelines will be created as each node
          is processed, up to the number specified by --size. If the number of nodes in the pipeline is less
          than the value specified by --size, additional pipelines with no inbound node will not be created.
          If there are no inbound nodes to the parallel command, the number of pipelines specified by --size
          will always be created.
    '''
    name = 'parallel'
    readonly = True

    def getArgParser(self):
        pars = Cmd.getArgParser(self)

        pars.add_argument('--size', default=8,
            help='The number of parallel Storm pipelines to execute.')

        pars.add_argument('query',
            help='The query to execute in parallel.')

        return pars

    async def nextitem(self, inq):
        while True:
            item = await inq.get()
            if item is None:
                return

            yield item

    async def pipeline(self, runt, query, inq, outq, runtvars):

        opts = {'vars': runtvars}

        try:
            async with runt.getCmdRuntime(query, opts=opts) as subr:
                async for item in subr.execute(genr=self.nextitem(inq)):
                    await outq.put(item)

            await outq.put(None)

        except asyncio.CancelledError:  # pragma: no cover
            raise

        except Exception as e:
            await outq.put(e)

    async def execStormCmd(self, runt, genr):

        if not self.runtsafe:
            mesg = 'parallel arguments must be runtsafe.'
            raise s_exc.StormRuntimeError(mesg=mesg)

        size = await s_stormtypes.toint(self.opts.size)

        _query = await s_stormtypes.tostr(self.opts.query)
        query = await runt.getStormQuery(_query)

        async with runt.getSubRuntime(query) as subr:
            query.validate(subr)

        async with await s_base.Base.anit() as base:

            inq = asyncio.Queue(maxsize=size)
            outq = asyncio.Queue(maxsize=size)

            runtvars = self.runt.getScopeVars()

            tsks = 0
            try:
                while tsks < size:
                    await inq.put(await genr.__anext__())
                    base.schedCoro(self.pipeline(runt, query, inq, outq, runtvars))
                    tsks += 1
            except StopAsyncIteration:
                [await inq.put(None) for i in range(tsks)]

            # If a full set of tasks were created, keep pumping nodes into the queue
            if tsks == size:
                async def pump():
                    try:
                        async for pumpitem in genr:
                            await inq.put(pumpitem)
                        [await inq.put(None) for i in range(size)]
                    except Exception as e:
                        await outq.put(e)

                base.schedCoro(pump())

            # If no tasks were created, make a full set
            elif tsks == 0:
                tsks = size
                for i in range(size):
                    base.schedCoro(self.pipeline(runt, query, inq, outq, runtvars))
                [await inq.put(None) for i in range(tsks)]

            exited = 0
            while True:

                item = await outq.get()
                if isinstance(item, Exception):
                    raise item

                if item is None:
                    exited += 1
                    if exited == tsks:
                        return
                    continue

                yield item

class TeeCmd(Cmd):
    '''
    Execute multiple Storm queries on each node in the input stream, joining output streams together.

    Commands are executed in order they are given; unless the `--parallel` switch is provided.

    Examples:

        // Perform a pivot out and pivot in on a inet:ip node
        inet:ip=1.2.3.4 | tee { -> * } { <- * }

        // Also emit the inbound node
        inet:ip=1.2.3.4 | tee --join { -> * } { <- * }

        // Execute multiple enrichment queries in parallel.
        inet:ip=1.2.3.4 | tee -p { enrich.foo } { enrich.bar } { enrich.baz }

    '''
    name = 'tee'
    readonly = True

    def getArgParser(self):
        pars = Cmd.getArgParser(self)

        pars.add_argument('--join', '-j', default=False, action='store_true',
                          help='Emit inbound nodes after processing storm queries.')

        pars.add_argument('--parallel', '-p', default=False, action='store_true',
                          help='Run the storm queries in parallel instead of sequence. The node output order is not guaranteed.')

        pars.add_argument('query', nargs='*',
                          help='Specify a query to execute on the input nodes.')

        return pars

    async def execStormCmd(self, runt, genr):

        if not self.runtsafe:
            mesg = 'tee arguments must be runtsafe.'
            raise s_exc.StormRuntimeError(mesg=mesg)

        if not self.opts.query:
            raise s_exc.BadArg(mesg='Tee command must take at least one query as input.',
                               name=self.name)

        async with contextlib.AsyncExitStack() as stack:

            runts = []
            async def addQuery(text, origin=None):
                query = await runt.getStormQuery(text)
                subr = await stack.enter_async_context(runt.getSubRuntime(query))
                subr.storm_origin = origin
                runts.append(subr)

            for raw in self.opts.query:
                if isinstance(raw, s_stormtypes.Query):
                    await addQuery(raw.text, origin=raw.origin)
                    continue

                arg = await s_stormtypes.toprim(raw)
                if isinstance(arg, str):
                    await addQuery(arg)
                    continue

                # if an argument is a container/iterable, we'll add
                # whatever content is in it as query text
                for text in arg:
                    await addQuery(text)

            size = len(runts)
            outq_size = size * 2
            node = None
            async for node, path in genr:

                if self.opts.parallel and runts:

                    outq = asyncio.Queue(maxsize=outq_size)
                    for subr in runts:
                        subg = s_common.agen((node, path.fork(node, None)))
                        self.runt.schedCoro(self.pipeline(subr, outq, genr=subg))

                    exited = 0

                    while True:
                        item = await outq.get()

                        if isinstance(item, Exception):
                            raise item

                        if item is None:
                            exited += 1
                            if exited == size:
                                break
                            continue  # pragma: no cover

                        yield item

                else:

                    for subr in runts:
                        subg = s_common.agen((node, path.fork(node, None)))
                        async for subitem in subr.execute(genr=subg):
                            yield subitem

                if self.opts.join:
                    yield node, path

            if node is None and self.runtsafe:
                if self.opts.parallel and runts:

                    outq = asyncio.Queue(maxsize=outq_size)
                    for subr in runts:
                        self.runt.schedCoro(self.pipeline(subr, outq))

                    exited = 0

                    while True:
                        item = await outq.get()

                        if isinstance(item, Exception):
                            raise item

                        if item is None:
                            exited += 1
                            if exited == size:
                                break
                            continue  # pragma: no cover

                        yield item

                else:
                    for subr in runts:
                        async for subitem in subr.execute():
                            yield subitem

    async def pipeline(self, runt, outq, genr=None):
        try:
            async for subitem in runt.execute(genr=genr):
                await outq.put(subitem)

            await outq.put(None)

        except Exception as e:
            await outq.put(e)


class TreeCmd(Cmd):
    '''
    Walk elements of a tree using a recursive pivot.

    Examples:

        // pivot upward yielding each FQDN
        inet:fqdn=www.vertex.link | tree { :domain -> inet:fqdn }
    '''
    name = 'tree'
    readonly = True

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('query', help='The pivot query')
        return pars

    async def execStormCmd(self, runt, genr):

        if not self.runtsafe:
            mesg = 'tree query must be runtsafe.'
            raise s_exc.StormRuntimeError(mesg=mesg)

        text = await s_stormtypes.tostr(self.opts.query)

        async def recurse(node, path):

            yield node, path

            async for nnode, npath in node.storm(runt, text, path=path):
                async for item in recurse(nnode, npath):
                    yield item

        try:

            async for node, path in genr:
                async for nodepath in recurse(node, path):
                    yield nodepath

        except s_exc.RecursionLimitHit:
            raise s_exc.StormRuntimeError(mesg='tree command exceeded maximum depth') from None

class ScrapeCmd(Cmd):
    '''
    Use textual properties of existing nodes to find other easily recognizable nodes.

    Examples:

        // Scrape properties from inbound nodes and create standalone nodes.
        inet:search:query | scrape

        // Scrape properties from inbound nodes and make refs light edges to the scraped nodes.
        inet:search:query | scrape --refs

        // Scrape only the :engine and :text props from the inbound nodes.
        inet:search:query | scrape :text :engine

        // Scrape the primary property from the inbound nodes.
        it:dev:str | scrape $node.repr()

        // Scrape properties inbound nodes and yield newly scraped nodes.
        inet:search:query | scrape --yield

        // Skip re-fanging text before scraping.
        inet:search:query | scrape --skiprefang

        // Limit scrape to specific forms.
        inet:search:query | scrape --forms (inet:fqdn, inet:ip)
    '''

    name = 'scrape'

    def getArgParser(self):
        pars = Cmd.getArgParser(self)

        pars.add_argument('--refs', '-r', default=False, action='store_true',
                          help='Create refs light edges to any scraped nodes from the input node')
        pars.add_argument('--yield', dest='doyield', default=False, action='store_true',
                          help='Include newly scraped nodes in the output')
        pars.add_argument('--skiprefang', dest='dorefang', default=True, action='store_false',
                          help='Do not remove de-fanging from text before scraping')
        pars.add_argument('--forms', default=[],
                          help='Only scrape values which match specific forms.')
        pars.add_argument('values', nargs='*',
                          help='Specific relative properties or variables to scrape')
        return pars

    async def execStormCmd(self, runt, genr):

        node = None
        async for node, path in genr:  # type: s_node.Node, s_node.Path

            refs = await s_stormtypes.toprim(self.opts.refs)
            forms = await s_stormtypes.toprim(self.opts.forms)
            refang = await s_stormtypes.tobool(self.opts.dorefang)

            if isinstance(forms, str):
                forms = forms.split(',')
            elif not isinstance(forms, (tuple, list, set)):
                forms = (forms,)

            todo = await s_stormtypes.toprim(self.opts.values)

            # if a list of props haven't been specified, then default to ALL of them
            if not todo:
                todo = list(node.getProps().values())

            link = {'type': 'scrape'}
            for text in todo:

                text = str(text)

                async for (form, valu, norminfo, _, _) in self.runt.view.scrapeIface(text, refang=refang):
                    if forms and form not in forms:
                        continue

                    nnode = await node.view.addNode(form, valu, norminfo=norminfo)
                    npath = path.fork(nnode, link)

                    if refs:
                        if node.form.isrunt:
                            mesg = f'Edges cannot be used with runt nodes: {node.form.full}'
                            await runt.warn(mesg)
                        else:
                            await node.addEdge('refs', nnode.nid, n2form=nnode.form.name)

                    if self.opts.doyield:
                        yield nnode, npath

            if not self.opts.doyield:
                yield node, path

        if self.runtsafe and node is None:

            forms = await s_stormtypes.toprim(self.opts.forms)
            refang = await s_stormtypes.tobool(self.opts.dorefang)

            if isinstance(forms, str):
                forms = forms.split(',')
            elif not isinstance(forms, (tuple, list, set)):
                forms = (forms,)

            for item in self.opts.values:
                text = str(await s_stormtypes.toprim(item))

                async for (form, valu, norminfo, _, _) in self.runt.view.scrapeIface(text, refang=refang):
                    if forms and form not in forms:
                        continue

                    addnode = await runt.view.addNode(form, valu, norminfo=norminfo)
                    if self.opts.doyield:
                        yield addnode, runt.initPath(addnode)

class LiftByVerb(Cmd):
    '''
    Lift nodes from the current view by an light edge verb.

    Examples:

        // Lift all the n1 nodes for the light edge "foo"
        lift.byverb "foo"

        // Lift all the n2 nodes for the light edge "foo"
        lift.byverb --n2 "foo"

    Notes:

        Only a single instance of a node will be yielded from this command
        when that node is lifted via the light edge membership.
    '''
    name = 'lift.byverb'

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('verb', type='str', required=True,
                          help='The edge verb to lift nodes by.')
        pars.add_argument('--n2', action='store_true', default=False,
                          help='Lift by the N2 value instead of N1 value.')
        return pars

    async def iterEdgeNodes(self, verb, idenset, n2=False):
        if n2:
            async for (_, _, n2) in self.runt.view.getEdges(verb):
                if n2 in idenset:
                    continue
                await idenset.add(n2)
                node = await self.runt.view.getNodeByNid(n2)
                if node:
                    yield node
        else:
            async for (n1, _, _) in self.runt.view.getEdges(verb):
                if n1 in idenset:
                    continue
                await idenset.add(n1)
                node = await self.runt.view.getNodeByNid(n1)
                if node:
                    yield node

    async def execStormCmd(self, runt, genr):

        core = self.runt.view.core

        async with await s_spooled.Set.anit(dirn=core.dirn, cell=core) as idenset:

            if self.runtsafe:
                verb = await s_stormtypes.tostr(self.opts.verb)
                n2 = self.opts.n2

                async for x in genr:
                    yield x

                async for node in self.iterEdgeNodes(verb, idenset, n2):
                    yield node, runt.initPath(node)

            else:
                async for _node, _path in genr:
                    verb = await s_stormtypes.tostr(self.opts.verb)
                    n2 = self.opts.n2

                    yield _node, _path

                    link = {'type': 'runtime'}
                    async for node in self.iterEdgeNodes(verb, idenset, n2):
                        yield node, _path.fork(node, link)

class EdgesDelCmd(Cmd):
    '''
    Bulk delete light edges from input nodes.

    Examples:

        // Delete all "foo" light edges from an inet:ip
        inet:ip=1.2.3.4 | edges.del foo

        // Delete light edges with any verb from a node
        inet:ip=1.2.3.4 | edges.del *

        // Delete all "foo" light edges to an inet:ip
        inet:ip=1.2.3.4 | edges.del foo --n2
    '''
    name = 'edges.del'

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('verb', type='str', help='The verb of light edges to delete.')

        pars.add_argument('--n2', action='store_true', default=False,
                          help='Delete light edges where input node is N2 instead of N1.')
        return pars

    async def delEdges(self, node, verb, n2=False):
        if n2:
            n2nid = node.nid
            async for (v, n1nid) in node.iterEdgesN2(verb):
                if (n1 := await self.runt.view.getNodeByNid(n1nid)) is not None:
                    await n1.delEdge(v, n2nid)

        else:
            async for (v, n2nid) in node.iterEdgesN1(verb):
                await node.delEdge(v, n2nid)

    async def execStormCmd(self, runt, genr):

        if self.runtsafe:
            n2 = self.opts.n2
            verb = await s_stormtypes.tostr(self.opts.verb)

            if verb == '*':
                runt.layerConfirm(('node', 'edge', 'del'))
                verb = None
            else:
                runt.layerConfirm(('node', 'edge', 'del', verb))

            async for node, path in genr:
                await self.delEdges(node, verb, n2)
                yield node, path

        else:
            async for node, path in genr:
                n2 = self.opts.n2
                verb = await s_stormtypes.tostr(self.opts.verb)

                if verb == '*':
                    runt.layerConfirm(('node', 'edge', 'del'))
                    verb = None
                else:
                    runt.layerConfirm(('node', 'edge', 'del', verb))

                await self.delEdges(node, verb, n2)
                yield node, path

class OnceCmd(Cmd):
    '''
    The once command is used to filter out nodes which have already been processed
    via the use of a named key. It includes an optional parameter to allow the node
    to pass the filter again after a given amount of time.

    For example, to run an enrichment command on a set of nodes just once:

        file:bytes#my.files | once enrich:foo | enrich.foo

    The once command filters out any nodes which have previously been through any other
    use of the "once" command using the same <name> (in this case "enrich:foo").

    You may also specify the --asof option to allow nodes to pass the filter after a given
    amount of time. For example, the following command will allow any given node through
    every 2 days:

        file:bytes#my.files | once enrich:foo --asof "-2 days" | enrich.foo

    Use of "--asof now" or any future date or positive relative time offset will always
    allow the node to pass the filter.

    State tracking data for the once command is stored as nodedata which is stored in your
    view's write layer, making it view-specific. So if you have two views, A and B, and they
    do not share any layers between them, and you execute this query in view A:

        inet:ip=8.8.8.8 | once enrich:address | enrich.baz

    And then you run it in view B, the node will still pass through the once command to the
    enrich.baz portion of the query because the tracking data for the once command does not
    yet exist in view B.
    '''
    name = 'once'

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('name', type='str', help='Name of the action to only perform once.')
        pars.add_argument('--asof', default=None, type='time', help='The associated time the name was updated/performed.')
        return pars

    async def execStormCmd(self, runt, genr):

        async for node, path in genr:

            tick = s_common.now()
            name = await s_stormtypes.tostr(self.opts.name)
            key = f'once:{name}'

            envl = await node.getData(key)

            if envl is not None:
                asof = self.opts.asof

                last = envl.get('tick')

                # edge case to account for old storage format
                if last is None:
                    await node.setData(key, {'tick': tick})

                if last is None or asof is None or last > asof:
                    await asyncio.sleep(0)
                    continue

            await node.setData(key, {'tick': tick})

            yield node, path

class TagPruneCmd(Cmd):
    '''
    Prune a tag (or tags) from nodes.

    This command will delete the tags specified as parameters from incoming nodes,
    as well as all of their parent tags that don't have other tags as children.

    For example, given a node with the tags:

        #parent
        #parent.child
        #parent.child.grandchild

    Pruning the parent.child.grandchild tag would remove all tags. If the node had
    the tags:

        #parent
        #parent.child
        #parent.child.step
        #parent.child.grandchild

    Pruning the parent.child.grandchild tag will only remove the parent.child.grandchild
    tag as the parent tags still have other children.

    Examples:

        // Prune the parent.child.grandchild tag
        inet:ip=1.2.3.4 | tag.prune parent.child.grandchild
    '''
    name = 'tag.prune'

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('tags', default=[], nargs='*', help='Names of tags to prune.')
        return pars

    def hasChildTags(self, node, tag):
        pref = tag + '.'
        for ntag in node.getTagNames():
            if ntag.startswith(pref):
                return True
        return False

    async def execStormCmd(self, runt, genr):

        if self.runtsafe:
            tagargs = [await s_stormtypes.tostr(t) for t in self.opts.tags]

            tags = {}
            for tag in tagargs:
                root = tag.split('.')[0]
                runt.layerConfirm(('node', 'tag', 'del', root))
                tags[tag] = s_chop.tags(tag)[-2::-1]

            async for node, path in genr:
                for tag, parents in tags.items():
                    await node.delTag(tag)

                    for parent in parents:
                        if not self.hasChildTags(node, parent):
                            await node.delTag(parent)
                        else:
                            break

                yield node, path

        else:
            permcache = set([])

            async for node, path in genr:
                tagargs = [await s_stormtypes.tostr(t) for t in self.opts.tags]

                tags = {}
                for tag in tagargs:
                    root = tag.split('.')[0]
                    if root not in permcache:
                        runt.layerConfirm(('node', 'tag', 'del', root))
                        permcache.add(root)

                    tags[tag] = s_chop.tags(tag)[-2::-1]

                for tag, parents in tags.items():
                    await node.delTag(tag)

                    for parent in parents:
                        if not self.hasChildTags(node, parent):
                            await node.delTag(parent)
                        else:
                            break

                yield node, path

class RunAsCmd(Cmd):
    '''
    Execute a storm query as a specified user.

    NOTE: This command requires admin privileges.

    NOTE: Heavy objects (for example a View or Layer) are bound to the context which they
          are instantiated in and methods on them will be run using the user in that
          context. This means that executing a method on a variable containing a heavy
          object which was instantiated outside of the runas command and then used
          within the runas command will check the permissions of the outer user, not
          the one specified by the runas command.

    Examples:

        // Create a node as another user.
        runas someuser { [ inet:fqdn=foo.com ] }
    '''

    name = 'runas'
    events = (
        'print',
        'warn',
        'input',
        'storm:fire',
        'csv:row',
    )

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('user', help='The user name or iden to execute the storm query as.')
        pars.add_argument('storm', help='The storm query to execute.')
        pars.add_argument('--asroot', default=False, action='store_true', help='Propagate asroot to query subruntime.')

        return pars

    async def execStormCmd(self, runt, genr):

        if not runt.isAdmin():
            mesg = 'The runas command requires admin privileges.'
            raise s_exc.AuthDeny(mesg=mesg, user=self.runt.user.iden, username=self.runt.user.name)

        core = runt.view.core

        node = None
        async for node, path in genr:

            user = await s_stormtypes.tostr(self.opts.user)
            text = await s_stormtypes.tostr(self.opts.storm)

            user = await core.auth.reqUserByNameOrIden(user)
            query = await runt.getStormQuery(text)

            opts = {'vars': path.vars}

            async with await Runtime.anit(query, runt.view, user=user, opts=opts, root=runt) as subr:
                subr.debug = runt.debug
                subr.readonly = runt.readonly

                if self.opts.asroot:
                    subr.asroot = runt.asroot

                subr._warnonce_keys = runt.bus._warnonce_keys
                with subr.onWithMulti(self.events, runt.bus.dist) as filtsubr:
                    try:
                        async for item in filtsubr.execute():
                            await asyncio.sleep(0)
                    finally:
                        # finalize while forwarding is still installed
                        await subr.finiStormObjs()

            yield node, path

        if node is None and self.runtsafe:
            user = await s_stormtypes.tostr(self.opts.user)
            text = await s_stormtypes.tostr(self.opts.storm)

            query = await runt.getStormQuery(text)
            user = await core.auth.reqUserByNameOrIden(user)

            opts = {'user': user}

            async with await Runtime.anit(query, runt.view, user=user, opts=opts, root=runt) as subr:
                subr.debug = runt.debug
                subr.readonly = runt.readonly

                if self.opts.asroot:
                    subr.asroot = runt.asroot

                subr._warnonce_keys = runt.bus._warnonce_keys
                with subr.onWithMulti(self.events, runt.bus.dist) as filtsubr:
                    try:
                        async for item in filtsubr.execute():
                            await asyncio.sleep(0)
                    finally:
                        # finalize while forwarding is still installed
                        await subr.finiStormObjs()

class IntersectCmd(Cmd):
    '''
    Yield an intersection of the results of running inbound nodes through a pivot.

    NOTE:
        This command must consume the entire inbound stream to produce the intersection.
        This type of stream consuming before yielding results can cause the query to appear
        laggy in comparison with normal incremental stream operations.

    Examples:

        // Show the it:mitre:attack:technique nodes common to several groups
        it:mitre:attack:group*in=(G0006, G0007) | intersect { -> it:mitre:attack:technique }
    '''
    name = 'intersect'
    readonly = True

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('query', required=True, help='The pivot query to run each inbound node through.')

        return pars

    async def execStormCmd(self, runt, genr):

        if not self.runtsafe:
            mesg = 'intersect arguments must be runtsafe.'
            raise s_exc.StormRuntimeError(mesg=mesg)

        core = self.runt.view.core

        async with await s_spooled.Dict.anit(dirn=core.dirn, cell=core) as counters:
            async with await s_spooled.Dict.anit(dirn=core.dirn, cell=core) as pathvars:

                text = await s_stormtypes.tostr(self.opts.query)
                query = await runt.getStormQuery(text)

                # Note: The intersection works by counting the # of nodes inbound to the command.
                # For each node which is emitted from the pivot, we increment a counter, mapping
                # the nid -> count. We then iterate over the counter, and only yield nodes which
                # have a nid -> count equal to the # of inbound nodes we consumed.

                count = 0
                async for node, path in genr:
                    count += 1
                    await asyncio.sleep(0)
                    async with runt.getSubRuntime(query) as subr:
                        subg = s_common.agen((node, path))
                        async for subn, subp in subr.execute(genr=subg):
                            curv = counters.get(subn.nid)
                            if curv is None:
                                await counters.set(subn.nid, 1)
                            else:
                                await counters.set(subn.nid, curv + 1)
                            await pathvars.set(subn.nid, await s_stormtypes.toprim(subp.vars))
                            await asyncio.sleep(0)

                for nid, hits in counters.items():

                    if hits != count:
                        await asyncio.sleep(0)
                        continue

                    node = await runt.view.getNodeByNid(nid)
                    if node is not None:
                        path = runt.initPath(node)
                        path.vars.update(pathvars.get(nid))
                        yield (node, path)

css4_colors = {
    'aliceblue',
    'antiquewhite',
    'aqua',
    'aquamarine',
    'azure',
    'beige',
    'bisque',
    'black',
    'blanchedalmond',
    'blue',
    'blueviolet',
    'brown',
    'burlywood',
    'cadetblue',
    'chartreuse',
    'chocolate',
    'coral',
    'cornflowerblue',
    'cornsilk',
    'crimson',
    'cyan',
    'darkblue',
    'darkcyan',
    'darkgoldenrod',
    'darkgray',
    'darkgreen',
    'darkgrey',
    'darkkhaki',
    'darkmagenta',
    'darkolivegreen',
    'darkorange',
    'darkorchid',
    'darkred',
    'darksalmon',
    'darkseagreen',
    'darkslateblue',
    'darkslategray',
    'darkslategrey',
    'darkturquoise',
    'darkviolet',
    'deeppink',
    'deepskyblue',
    'dimgray',
    'dimgrey',
    'dodgerblue',
    'firebrick',
    'floralwhite',
    'forestgreen',
    'fuchsia',
    'gainsboro',
    'ghostwhite',
    'gold',
    'goldenrod',
    'gray',
    'green',
    'greenyellow',
    'grey',
    'honeydew',
    'hotpink',
    'indianred',
    'indigo',
    'ivory',
    'khaki',
    'lavender',
    'lavenderblush',
    'lawngreen',
    'lemonchiffon',
    'lightblue',
    'lightcoral',
    'lightcyan',
    'lightgoldenrodyellow',
    'lightgray',
    'lightgreen',
    'lightgrey',
    'lightpink',
    'lightsalmon',
    'lightseagreen',
    'lightskyblue',
    'lightslategray',
    'lightslategrey',
    'lightsteelblue',
    'lightyellow',
    'lime',
    'limegreen',
    'linen',
    'magenta',
    'maroon',
    'mediumaquamarine',
    'mediumblue',
    'mediumorchid',
    'mediumpurple',
    'mediumseagreen',
    'mediumslateblue',
    'mediumspringgreen',
    'mediumturquoise',
    'mediumvioletred',
    'midnightblue',
    'mintcream',
    'mistyrose',
    'moccasin',
    'navajowhite',
    'navy',
    'oldlace',
    'olive',
    'olivedrab',
    'orange',
    'orangered',
    'orchid',
    'palegoldenrod',
    'palegreen',
    'paleturquoise',
    'palevioletred',
    'papayawhip',
    'peachpuff',
    'peru',
    'pink',
    'plum',
    'powderblue',
    'purple',
    'rebeccapurple',
    'red',
    'rosybrown',
    'royalblue',
    'saddlebrown',
    'salmon',
    'sandybrown',
    'seagreen',
    'seashell',
    'sienna',
    'silver',
    'skyblue',
    'slateblue',
    'slategray',
    'slategrey',
    'snow',
    'springgreen',
    'steelblue',
    'tan',
    'teal',
    'thistle',
    'tomato',
    'turquoise',
    'violet',
    'wheat',
    'white',
    'whitesmoke',
    'yellow',
    'yellowgreen',
}

hexcolor_regex = regex.compile('^#[0-9a-fA-F]{6}$')
class ColorizeCmd(Cmd):
    '''
    Add metadata to nodes which can be used to colorize them during display.
    '''
    name = 'colorize'
    readonly = True

    def getArgParser(self):
        pars = Cmd.getArgParser(self)
        pars.add_argument('color', type='str', required=True, help='A color in six digit "#rrggbb" syntax or a CSS color name.')
        return pars

    async def execStormCmd(self, runt, genr):

        async for node, path in genr:

            color = await s_stormtypes.tostr(self.opts.color)
            if color:
                if color.lower() not in css4_colors and hexcolor_regex.match(color) is None:
                    mesg = 'Color must be a CSS4 color name or a six digit hex color code prefixed with a #.'
                    raise s_exc.BadArg(mesg=mesg)

                path.display = {'color': color}

            yield (node, path)
