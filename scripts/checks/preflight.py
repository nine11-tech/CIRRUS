"""Read-only capability report; does not certify DevStack compatibility."""
import json
import os
import platform
import shutil
from pathlib import Path


def report():
    release = Path('/proc/sys/kernel/osrelease')
    kernel = release.read_text().lower() if release.exists() else platform.release().lower()
    return {
        'os': platform.system(), 'architecture': platform.machine(),
        'python': platform.python_version(),
        'wsl': 'microsoft' in kernel,
        'systemd_runtime': Path('/run/systemd/system').is_dir(),
        'kvm_accessible': os.access('/dev/kvm', os.R_OK | os.W_OK),
        'tools': {t: bool(shutil.which(t)) for t in ('git', 'bash', 'make', 'docker', 'terraform', 'kubectl')},
        'devstack_compatibility': 'NOT VERIFIED',
    }


if __name__ == '__main__':
    print(json.dumps(report(), indent=2))
