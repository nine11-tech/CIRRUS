"""S03-23 (#60): with the HA tier off, the chart renders byte for byte what a baseline commit renders.

    python3 scripts/checks/ha_render_diff.py --baseline REF [--work DIR]

REF is a commit of this repository (for #60's chart wiring: the dev commit it branched from). The
chart, the render fixture, the release values template, versions.toml and the converter are taken
from REF with `git archive` into DIR (default: a new temporary folder; with Docker in a container,
give a folder the Docker host can mount). Both charts are rendered by k8s_render.py's pinned helm
(no network, read-only):

  fixture  values-fixture.yaml, as `make k8s-render` renders it
  release  the chart's values.yaml with values-release.example.yaml filled synthetically once
           (release_values.synthetic_fill) and the same filled text given to both charts

The helm output must be identical, so the default and release (x1, #61) manifests are unchanged.
Exit 0 = identical, 1 = different or a render failed, 2 = usage.
"""
import argparse
import hashlib
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import k8s_render  # noqa: E402
import release_values  # noqa: E402

ROOT = k8s_render.ROOT
PATHS = (k8s_render.CHART, k8s_render.VALUES, k8s_render.MANIFEST, k8s_render.CONVERTER,
         'infrastructure/kubernetes/values-release.example.yaml')


def extract(root, ref, folder):
    """`git archive` of PATHS at ref, unpacked into folder."""
    archive = Path(folder) / 'baseline.tar'
    result = subprocess.run(['git', '-C', str(root), 'archive', '--format=tar', '-o', str(archive), ref, '--', *PATHS],
                            capture_output=True, text=True)
    if result.returncode:
        raise ValueError(f'git archive {ref} failed (is every input there at {ref}?): {result.stderr.strip()[-500:]}')
    target = Path(folder) / 'baseline'
    target.mkdir()
    with tarfile.open(archive) as tar:
        tar.extractall(target, filter='data')
    return target


def renders(root, filled):
    """{case: (exit status, helm output, stderr)} for one checkout."""
    return {'fixture': k8s_render.helm(root),
            'release': k8s_render.helm(root, values=release_values.CHART_VALUES, override=filled)}


def compare(current, baseline):
    """(problems, report lines) for two renders() results."""
    problems, report = [], []
    for case in current:
        (status, out, err), (base_status, base_out, base_err) = current[case], baseline[case]
        if status or base_status:
            problems.append(f'{case}: render failed (current exit {status}, baseline exit {base_status}): '
                            f'{(err or base_err).strip()[-1000:]}')
            continue
        digest, base_digest = (hashlib.sha256(text.encode()).hexdigest() for text in (out, base_out))
        report.append(f'{case}: current sha256 {digest}, baseline sha256 {base_digest}, {len(out)} bytes')
        if out != base_out:
            problems.append(f'{case}: the render differs from the baseline')
    return problems, report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--baseline', required=True, help='the commit to compare with')
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--work', type=Path, help='an empty folder for the baseline checkout')
    args = parser.parse_args(argv)
    root = args.root.resolve()
    template = (root / 'infrastructure/kubernetes/values-release.example.yaml').read_text(encoding='utf-8')
    filled, _ = release_values.synthetic_fill(template)
    with tempfile.TemporaryDirectory(dir=args.work) as folder:
        try:
            baseline_root = extract(root, args.baseline, folder)
        except ValueError as error:
            print(f'FAIL: {error}')
            return 1
        problems, report = compare(renders(root, filled), renders(baseline_root, filled))
    print('\n'.join(report + problems + ([] if problems else
          [f'PASS: the fixture and release renders equal {args.baseline}\'s byte for byte'])))
    return 1 if problems else 0


if __name__ == '__main__':
    raise SystemExit(main())
