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

# time (in micros) constants
second = 1000000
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
# the current storage version of the Axon blob.lmdb slab
AXON_BLOB_STORVERS = 1

# Socket constants
UNIX_SOCKET_PATH_MAX = 103

# Storm class constants. A method name with the reserved prefix may only be
# declared for one of the built-in methods which the runtime invokes.
STORM_BUILTIN_PREFIX = '__storm_'
STORM_BUILTIN_METHODS = ('__storm_init', '__storm_fini')

# public names which every Storm class instance provides, and which a class
# may therefore not declare as a method or set as an instance value.
STORM_RESERVED_NAMES = ('fini',)

# The default number of seconds before a Storm input request expires.
STORM_INPUT_TIMEOUT = 300

# The maximum number of seconds before a Storm input request expires.
STORM_INPUT_TIMEOUT_MAX = 86400

# The maximum nesting depth of view hooks.
VIEW_HOOK_MAX_DEPTH = 256

# The maximum number of characters in an AHA certificate revocation reason.
AHA_REVOKE_REASON_MAX = 1024

# The range of values a Cortex counter may hold.
COUNTER_MIN = -2 ** 63
COUNTER_MAX = 2 ** 63 - 1

# Cell boot phases, in order.
BOOT_PHASE_EARLY = 1
BOOT_PHASE_STORAGE = 2
BOOT_PHASE_NEXUS = 3
BOOT_PHASE_RUNTIME = 4
BOOT_PHASE_NETWORK = 5

# The base URL of the Vertex Hub.
VERTEX_HUB_URL = 'https://hub.vertex.link'
