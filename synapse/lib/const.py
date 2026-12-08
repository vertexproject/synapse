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
    'synapse-blockchain': '1.0.0',
    'synapse-jira': '4.0.0',
    'synapse-malwarebazaar': '4.0.0',
    'synapse-psl': '1.0.0',
    'synapse-tor': '5.0.0',
    'synapse-urlscan': '4.0.0',
    'synapse-zetalytics': '1.2.1',
}

# Power-Ups which are retired and have no Synapse 3.x release. They are not
# held to the 3.x readiness checks, and the 3.x migration removes them along
# with their state. Keep in step with CORTEX_PKG_RETIRED in the 3.x migrator.
V3_RETIRED_PKGS = frozenset((
    'synapse-google-ct',
    'synapse-mandiant',
    'synapse-mitre-cve',
    'synapse-passivetotal',
    'synapse-utils',
    'vertex',
    'vertex-threat-intel',
    'vertex-triage',
))

# Author URL of Power-Ups published by The Vertex Project
VERTEX_PKG_AUTHOR_URL = 'https://vertex.link'

# The maximum nesting depth of view hooks.
VIEW_HOOK_MAX_DEPTH = 256
