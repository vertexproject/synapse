# Logging related constants
import logging

LOG_FORMAT = '%(asctime)s [%(levelname)s] %(message)s ' \
             '[%(filename)s:%(funcName)s:%(threadName)s:%(processName)s]'
LOG_LEVEL_CHOICES = {
    'DEBUG': logging.DEBUG,
    'INFO': logging.INFO,
    'WARNING': logging.WARNING,
    'ERROR': logging.ERROR,
    'CRITICAL': logging.CRITICAL,
}
LOG_LEVEL_INVERSE_CHOICES = {v: k for k, v in LOG_LEVEL_CHOICES.items()}

# Math related constants
kilobyte = 1000
megabyte = 1000 * kilobyte
gigabyte = 1000 * megabyte
terabyte = 1000 * gigabyte
petabyte = 1000 * terabyte
exabyte = 1000 * petabyte
zettabyte = 1000 * exabyte
yottabyte = 1000 * zettabyte

kibibyte = 1024
mebibyte = 1024 * kibibyte
gibibyte = 1024 * mebibyte
tebibyte = 1024 * gibibyte
pebibyte = 1024 * tebibyte
exbibyte = 1024 * pebibyte
zebibyte = 1024 * exbibyte
yobibyte = 1024 * zebibyte

# time (in millis) constants
second = 1000
minute = second * 60
hour = minute * 60
day = hour * 24
week = day * 7
month = day * 30
year = day * 365

# function specific constants shared across multiple files
layer_pdef_csize = 1_000
layer_pdef_qsize = 10_000
layer_pdef_csize_max = 1_000
layer_pdef_qsize_max = 10_000
assert layer_pdef_csize <= layer_pdef_csize_max
assert layer_pdef_qsize <= layer_pdef_qsize_max

# HTTP header constants
MAX_LINE_SIZE = kibibyte * 64
MAX_FIELD_SIZE = kibibyte * 64

# Axon constants
AXON_READY_TIMEOUT = 300  # seconds

# Socket constants
UNIX_SOCKET_PATH_MAX = 103

# Minimum Power-Up versions which are ready for Synapse 3.x
V3_READY_PKG_VERSIONS = {
    'synapse-alienvault': '4.0.0',
    'synapse-assemblyline': '1.0.0',
    'synapse-blockchain': '1.0.0',
    'synapse-censys': '8.0.0',
    'synapse-crowdstrike': '2.1.0',
    'synapse-google-ti': '0.1.0',
    'synapse-intel471': '5.0.0',
    'synapse-jira': '4.0.0',
    'synapse-malwarebazaar': '4.0.0',
    'synapse-mitre-attack': '2.5.0',
    'synapse-nist-nvd': '4.0.0',
    'synapse-psl': '1.0.0',
    'synapse-recordedfuture': '3.0.0',
    'synapse-rss': '5.0.0',
    'synapse-shodan': '6.1.2',
    'synapse-splunk': '2.0.0',
    'synapse-spur': '2.0.0',
    'synapse-tor': '5.0.0',
    'synapse-urlscan': '4.0.0',
    'synapse-us-cisa': '3.0.0',
    'synapse-virustotal': '8.0.0',
    'synapse-zetalytics': '1.2.1',
}

# Power-Ups which are retired and have no Synapse 3.x release. They are not
# held to the 3.x readiness checks, and the 3.x migration removes them along
# with their state. Keep in step with CORTEX_PKG_RETIRED in the 3.x migrator.
V3_RETIRED_PKGS = frozenset((
    'synapse-databricks',
    'synapse-google-ct',
    'synapse-mandiant',
    'synapse-mitre-cve',
    'synapse-nettools',
    'synapse-passivetotal',
    'synapse-sidepocket',
    'synapse-swarm',
    'synapse-utils',
    'vertex',
    'vertex-threat-intel',
    'vertex-triage',
))

# Advanced Power-Ups whose Storm package is renamed in Synapse 3.x, as the 2.x
# package name -> the 3.x one. They are not held to the 3.x readiness checks,
# and the 3.x migration moves their vaults, queues and package state to the
# 3.x name, which the 3.x service of each one installs when it is added.
# Optic keeps its name, but its Storm package is synapse-enterprise-optic.
# synapse-yara is merged into synapse-enterprise-fileparser. Keep in step with
# CORTEX_PKG_RENAMES in the 3.x migrator.
V3_RENAMED_PKGS = {
    'optic': 'synapse-enterprise-optic',
    'synapse-backup': 'synapse-enterprise-backup',
    'synapse-fileparser': 'synapse-enterprise-fileparser',
    'synapse-maxmind': 'synapse-enterprise-maxmind',
    'synapse-metrics': 'synapse-enterprise-metrics',
    'synapse-playwright': 'synapse-enterprise-playwright',
    'synapse-search': 'synapse-enterprise-search',
    'synapse-yara': 'synapse-enterprise-fileparser',
}

# The 2.x model migration queues of nodes which could not be migrated automatically. The Synapse 3.x migration drops
# every Cortex queue, so v3.prepare warns about each of these which still holds nodes. Keep in step with the
# cortex:queue:* rule of the carry plan in the 3.x migrator.
V3_MIGR_QUEUES = (
    ('model_0_2_31:nodes', 'it:sec:cpe', 'Review or repair them with $lib.model.migration.s.model_0_2_31'),
    ('model_0_2_35:nodes', 'inet:server, inet:client and inet:url',
     'Review them with $lib.queue.get(model_0_2_35:nodes)'),
    ('model_0_2_37:nodes', 'econ:bank:aba:rtn, econ:bank:iban and econ:bank:swift:bic',
     'Review or repair them with $lib.model.migration.s.model_0_2_37'),
    ('model_0_2_38:nodes', 'inet:url', 'Review or repair them with $lib.model.migration.s.model_0_2_38'),
)

# Author URL of Power-Ups published by The Vertex Project
VERTEX_PKG_AUTHOR_URL = 'https://vertex.link'

# The maximum nesting depth of view hooks.
VIEW_HOOK_MAX_DEPTH = 256
