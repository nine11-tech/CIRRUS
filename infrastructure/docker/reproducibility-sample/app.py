"""S01-06 sample: print a fixed line so a rebuilt image can be smoke-tested."""
import json
import platform
import sys

print(json.dumps({
    'sample': 'S01-06',
    'status': 'ok',
    'python': '.'.join(map(str, sys.version_info[:3])),
    'machine': platform.machine(),
}, sort_keys=True))
